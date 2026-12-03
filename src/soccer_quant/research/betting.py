"""Value-betting backtest: what a model's probabilities would actually have
earned against prices that were really on offer.

Rules (fixed before looking at the test seasons; `select_strategy` picks the
thresholds on validation seasons only):

- Price = the best **pre-closing** 1X2 price across six named books -- the
  line-shopping price available when the bet would have been placed. Never
  a closing price.
- Expected value per unit = `p_model * price - 1`, via
  `pricing.expected_value.ExpectedValue`. At most one bet per match: the
  selection with the highest EV, if it clears `min_edge` and `price <= max_odds`.
- **Closing Line Value** = `price * p_close - 1`, where `p_close` is
  Pinnacle's Shin-de-vigged closing probability. Positive CLV means the bet
  was taken at a better price than the sharpest market eventually settled
  on -- the standard, low-variance evidence of real edge, far less noisy
  than profit itself.
- Bankroll path: 25% Kelly (`risk.staking.FractionalKelly`, ADR-0004), each
  stake capped at `max_stake_fraction` of bankroll, all bets on a given day
  sized off that morning's bankroll.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal

import numpy as np
import pandas as pd

from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.risk.metrics import maximum_drawdown
from soccer_quant.risk.staking import FractionalKelly

OUTCOMES = ("H", "D", "A")


MAX_PRICE_RATIO = 1.25
"""Palpable-error filter: skip a bet whose price is more than 25% above
Pinnacle's own pre-closing price for the same selection. Gaps that large are
overwhelmingly stale or mistyped quotes a book would void under its
obvious-error rule, so counting them as winnings would overstate the edge.
Fixed a priori; it can only remove bets, never add them."""


@dataclass(frozen=True, slots=True)
class Strategy:
    min_edge: float
    max_odds: float


def select_bets(
    table: pd.DataFrame,
    prob_cols: Sequence[str],
    strategy: Strategy,
    *,
    price_prefix: str = "best_open",
    close_prefix: str | None = "p_close",
    reference_prefix: str = "ps_open",
) -> pd.DataFrame:
    """One row per bet placed, with flat-stake profit and CLV.

    The prefixes name the column families for the price taken, the sharp
    closing probability CLV is measured against (None for upcoming matches,
    which have no close yet), and the sharp pre-closing price the
    palpable-error filter compares to. Defaults are the historical study's
    (best of six books, Pinnacle); the live board and forward test use the
    wider live book set and Betfair Exchange.
    """
    probs = table[list(prob_cols)].to_numpy(dtype=float)
    prices = table[[f"{price_prefix}_{o}" for o in OUTCOMES]].to_numpy(dtype=float)
    if close_prefix is None:
        close = np.full(prices.shape, np.nan)
    else:
        close = table[[f"{close_prefix}_{o}" for o in OUTCOMES]].to_numpy(dtype=float)
    pinnacle = table[[f"{reference_prefix}_{o}" for o in OUTCOMES]].to_numpy(dtype=float)
    ev = probs * prices - 1.0
    allowed = (prices <= strategy.max_odds) & (prices <= MAX_PRICE_RATIO * pinnacle)
    ev = np.where(allowed & np.isfinite(ev), ev, -np.inf)
    pick = ev.argmax(axis=1)
    rows = np.arange(len(table))
    best_ev = ev[rows, pick]
    placed = best_ev > strategy.min_edge
    actual = table["result"].map({"H": 0, "D": 1, "A": 2}).to_numpy()
    price = prices[rows, pick]
    won = actual == pick
    bets = pd.DataFrame(
        {
            "date": table["date"].to_numpy(),
            "league": table["league"].to_numpy(),
            "season": table["season"].to_numpy(),
            "selection": np.array(OUTCOMES)[pick],
            "book": table[[f"{price_prefix}_book_{o}" for o in OUTCOMES]].to_numpy()[rows, pick],
            "price": price,
            "p_model": probs[rows, pick],
            "p_close": close[rows, pick],
            "ev": best_ev,
            "won": won,
            "profit": np.where(won, price - 1.0, -1.0),
            "clv": price * close[rows, pick] - 1.0,
        },
        index=table.index,
    )
    for column in ("home", "away"):
        if column in table:
            bets[column] = table[column].to_numpy()
    return pd.DataFrame(bets[placed].reset_index(drop=True))


@dataclass(frozen=True, slots=True)
class BetSummary:
    n_bets: int
    roi: float
    roi_low: float
    roi_high: float
    p_value: float
    mean_clv: float
    clv_low: float
    clv_high: float
    clv_beat_rate: float
    hit_rate: float
    mean_odds: float


def summarize(bets: pd.DataFrame, *, n_resamples: int = 5000, seed: int = 0) -> BetSummary:
    """Flat-stake ROI with a 95% bootstrap CI (resampling betting days),
    and a one-sided bootstrap p-value for ROI <= 0."""
    if bets.empty:
        nan = float("nan")
        return BetSummary(0, nan, nan, nan, nan, nan, nan, nan, nan, nan, nan)
    rng = np.random.default_rng(seed)
    days, inverse = np.unique(bets["date"].to_numpy(), return_inverse=True)
    profit = np.bincount(inverse, weights=bets["profit"].to_numpy(), minlength=len(days))
    count = np.bincount(inverse, minlength=len(days)).astype(float)
    draws = rng.integers(0, len(days), size=(n_resamples, len(days)))
    rois = profit[draws].sum(axis=1) / count[draws].sum(axis=1)
    low, high = np.percentile(rois, [2.5, 97.5])
    clv = np.bincount(inverse, weights=bets["clv"].to_numpy(), minlength=len(days))
    clvs = clv[draws].sum(axis=1) / count[draws].sum(axis=1)
    clv_low, clv_high = np.percentile(clvs, [2.5, 97.5])
    return BetSummary(
        n_bets=len(bets),
        roi=float(bets["profit"].mean()),
        roi_low=float(low),
        roi_high=float(high),
        p_value=float((rois <= 0.0).mean()),
        mean_clv=float(bets["clv"].mean()),
        clv_low=float(clv_low),
        clv_high=float(clv_high),
        clv_beat_rate=float((bets["clv"] > 0).mean()),
        hit_rate=float(bets["won"].mean()),
        mean_odds=float(bets["price"].mean()),
    )


def kelly_path(
    bets: pd.DataFrame,
    *,
    start: Decimal = Decimal("1000"),
    fraction: float = 0.25,
    max_stake_fraction: float = 0.02,
) -> pd.DataFrame:
    """Daily bankroll under fractional Kelly via the platform's own staking
    policy. Returns one row per betting day."""
    policy = FractionalKelly(fraction=fraction)
    bankroll = start
    records = []
    for date, day in bets.groupby("date", sort=True):
        morning = bankroll
        pnl = Decimal("0")
        for price, p_model, won in day[["price", "p_model", "won"]].itertuples(index=False):
            evaluation = ExpectedValue(
                model_probability=float(p_model),
                market_probability=1.0 / float(price),
                price=Decimal(str(round(float(price), 4))),
                expected_value=float(p_model) * float(price) - 1.0,
                edge=float(p_model) - 1.0 / float(price),
            )
            stake = min(
                policy.propose_stake(evaluation, bankroll=morning),
                morning * Decimal(str(max_stake_fraction)),
            )
            pnl += stake * (evaluation.price - 1) if won else -stake
        bankroll = morning + pnl
        records.append({"date": date, "bankroll": float(bankroll), "n_bets": len(day)})
    return pd.DataFrame(records)


def path_metrics(path: pd.DataFrame, start: float = 1000.0) -> dict[str, float]:
    if path.empty:
        return {"final": start, "max_drawdown": 0.0, "cagr": 0.0}
    equity = [Decimal(str(start)), *(Decimal(str(v)) for v in path["bankroll"])]
    years = max((path["date"].iloc[-1] - path["date"].iloc[0]).days / 365.25, 1e-9)
    final = float(path["bankroll"].iloc[-1])
    return {
        "final": final,
        "max_drawdown": maximum_drawdown(equity),
        "cagr": (final / start) ** (1.0 / years) - 1.0,
    }


def select_strategy(
    validation: pd.DataFrame,
    prob_cols: Sequence[str],
    grid: Iterable[Strategy],
    *,
    min_bets: int = 300,
) -> tuple[Strategy, pd.DataFrame]:
    """Pick the strategy with the best mean CLV on validation seasons (CLV,
    not ROI: it is the far less noisy estimate of edge)."""
    records = []
    for strategy in grid:
        bets = select_bets(validation, prob_cols, strategy)
        records.append(
            {
                "min_edge": strategy.min_edge,
                "max_odds": strategy.max_odds,
                "n_bets": len(bets),
                "mean_clv": float(bets["clv"].mean()) if len(bets) else float("nan"),
                "roi": float(bets["profit"].mean()) if len(bets) else float("nan"),
            }
        )
    table = pd.DataFrame(records)
    eligible = table[table["n_bets"] >= min_bets]
    best = eligible.iloc[int(np.argmax(eligible["mean_clv"].to_numpy()))]
    return Strategy(float(best["min_edge"]), float(best["max_odds"])), table

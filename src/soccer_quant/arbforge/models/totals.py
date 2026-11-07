"""Over/Under 2.5 goals: walk-forward probabilities, metrics and paper replay.

Same protocol as the 1X2 walk-forward (`walkforward`): season folds, weekly
blocks, history strictly before each block (asserted), and common
evaluation rows across models. Sources of P(over 2.5):

- `constant`: the share of overs in history (the naive baseline).
- `market`: Pinnacle pre-closing O/U 2.5, de-vigged (Shin, with a
  proportional fallback).
- `poisson`, `dixon_coles`: the same as-of fitted models as the 1X2
  walk-forward, via `lambdas()` and the repo's `scoreline_matrix`. P(over)
  comes from the full score grid (Dixon-Coles' low-score correction
  included).

Bettable prices are `history.SOFT_TOTALS_BOOKS` (bet365 and football-data's
best-price `max`). CLV is EV at the Pinnacle no-vig *closing* price.
Results go through the same `gate.evaluate_gate` as 1X2 models.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from soccer_quant.arbforge.backtest.replay import BetRecord, StrategyResult, concurrency_windows
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.models.history import SOFT_TOTALS_BOOKS, HistoricalMatch
from soccer_quant.arbforge.models.report import Metrics, ModelReport, calibration_bins
from soccer_quant.arbforge.models.walkforward import (
    DixonColesModel,
    PoissonModel,
    season_folds,
    weekly_blocks,
)
from soccer_quant.arbforge.scanner.ev import shin_devig
from soccer_quant.arbforge.sizing import floor_to_step, size_ev_bet
from soccer_quant.arbforge.sizing.breaker import CircuitBreaker
from soccer_quant.models import scoreline_matrix
from soccer_quant.pricing.expected_value import ExpectedValue

LINE = Decimal("2.5")
_EPS = 1e-15


def went_over(m: HistoricalMatch) -> bool:
    return m.home_goals + m.away_goals > LINE


def market_over(m: HistoricalMatch, *, closing: bool = False) -> float | None:
    prices = (m.close_ou25 if closing else m.pre_ou25).get("ps")
    if prices is None:
        return None
    return shin_devig(prices)[0]


class TotalsPredictor(Protocol):
    name: str

    def predict_over(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[float | None]: ...


@dataclass
class ConstantTotals:
    name: str = "constant"

    def predict_over(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[float | None]:
        if not history:
            return [None for _ in targets]
        rate = sum(went_over(m) for m in history) / len(history)
        return [rate for _ in targets]


@dataclass
class MarketTotals:
    name: str = "market"

    def predict_over(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[float | None]:
        del history
        return [market_over(m) for m in targets]


@dataclass
class ScorelineTotals:
    """P(over 2.5) from an as-of Poisson or Dixon-Coles score grid."""

    model: PoissonModel | DixonColesModel
    name: str

    def predict_over(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[float | None]:
        out: list[float | None] = []
        for lam in self.model.lambdas(history, targets):
            if lam is None:
                out.append(None)
                continue
            lh, la, rho = lam
            out.append(scoreline_matrix.build(lh, la, rho=rho).over_probability(LINE))
        return out


def totals_predictors(names: Sequence[str]) -> list[TotalsPredictor]:
    factories = {
        "constant": ConstantTotals,
        "market": MarketTotals,
        "poisson": lambda: ScorelineTotals(PoissonModel(), "poisson"),
        "dixon_coles": lambda: ScorelineTotals(DixonColesModel(), "dixon_coles"),
    }
    unknown = set(names) - set(factories)
    if unknown:
        raise ValueError(f"unknown totals models: {sorted(unknown)}")
    return [factories[n]() for n in names]  # type: ignore[operator]


@dataclass(frozen=True, slots=True)
class TotalsRow:
    match: HistoricalMatch
    fold: int
    p_over: dict[str, float]


@dataclass(slots=True)
class TotalsResult:
    rows: list[TotalsRow] = field(default_factory=list)
    folds: list[int] = field(default_factory=list)
    excluded_rows: int = 0
    model_names: tuple[str, ...] = ()


def run_totals_walk_forward(
    matches: Sequence[HistoricalMatch],
    predictors: Sequence[TotalsPredictor],
    *,
    min_train_seasons: int = 2,
) -> TotalsResult:
    ordered = sorted(matches, key=lambda m: (m.kickoff, m.match_id))
    kickoffs = [m.kickoff for m in ordered]
    result = TotalsResult(model_names=tuple(p.name for p in predictors))
    result.folds = season_folds(ordered, min_train_seasons)
    for season in result.folds:
        test = [m for m in ordered if m.season == season]
        for block in weekly_blocks(test):
            history = ordered[: bisect.bisect_left(kickoffs, block[0].kickoff)]
            if history and history[-1].kickoff >= block[0].kickoff:
                raise AssertionError("leakage: history reaches into the predicted block")
            per = {p.name: p.predict_over(history, block) for p in predictors}
            for j, m in enumerate(block):
                vals = {name: preds[j] for name, preds in per.items()}
                if any(v is None for v in vals.values()):
                    result.excluded_rows += 1
                    continue
                result.rows.append(
                    TotalsRow(m, season, {k: float(v) for k, v in vals.items() if v is not None})
                )
    return result


def _metrics(rows: Sequence[TotalsRow], model: str) -> Metrics:
    n = len(rows)
    pairs = [(r.p_over[model], float(went_over(r.match))) for r in rows]
    ll = -sum(math.log(min(max(p if y else 1 - p, _EPS), 1 - _EPS)) for p, y in pairs) / n
    brier = sum((p - y) ** 2 for p, y in pairs) / n
    acc = sum((p >= 0.5) == bool(y) for p, y in pairs) / n
    table, ece = calibration_bins(pairs)
    return Metrics(
        n=n, log_loss=ll, brier=brier, rps=float("nan"), accuracy=acc, ece=ece, calibration=table
    )


def evaluate_totals(result: TotalsResult) -> dict[str, ModelReport]:
    out: dict[str, ModelReport] = {}
    for model in result.model_names:
        by_fold = {
            f: _metrics([r for r in result.rows if r.fold == f], model)
            for f in result.folds
            if any(r.fold == f for r in result.rows)
        }
        out[model] = ModelReport(model, _metrics(result.rows, model), by_fold)
    return out


def best_soft_totals(m: HistoricalMatch) -> list[tuple[Decimal, str] | None]:
    """Best (price, book) for over and for under across bettable sources."""
    out: list[tuple[Decimal, str] | None] = []
    for i in range(2):
        offers = [(pair[i], b) for b, pair in m.pre_ou25.items() if b in SOFT_TOTALS_BOOKS]
        out.append(max(offers) if offers else None)
    return out


def _record(
    strat: StrategyResult,
    m: HistoricalMatch,
    side: int,
    book: str,
    price: Decimal,
    stake: Decimal,
    p: float,
    ev: float,
    bank: Decimal,
    sized_on: Decimal,
) -> Decimal:
    won = went_over(m) == (side == 0)
    pnl = stake * (price - 1) if won else -stake
    bank += pnl
    close = market_over(m, closing=True)
    close_side = None if close is None else (close if side == 0 else 1 - close)
    same_close = m.close_ou25.get(book)
    strat.bets.append(
        BetRecord(
            match_id=m.match_id,
            kickoff=m.kickoff,
            outcome=side,
            book=book,
            price=price,
            stake=stake,
            probability=p,
            expected_value=ev,
            clv=None if close_side is None else close_side * float(price) - 1,
            price_clv=float(price / same_close[side] - 1) if same_close else None,
            won=won,
            pnl=pnl,
            bankroll_after=bank,
            sized_on=sized_on,
        )
    )
    return bank


def _room(
    stake: Decimal, start: Decimal, open_stake: Decimal, settings: ArbForgeSettings
) -> Decimal:
    cap = Decimal(str(settings.max_open_fraction)) * start
    allowed = min(stake, floor_to_step(cap - open_stake, settings.stake_step))
    return allowed if allowed >= settings.min_bet else Decimal(0)


def replay_totals(
    name: str, result: TotalsResult, model: str, settings: ArbForgeSettings
) -> StrategyResult:
    """One bet per match at most (the better-EV side), sized with live rules
    within concurrency windows (see `backtest.replay.concurrency_windows`)."""
    strat = StrategyResult(name=name, starting_bankroll=settings.bankroll)
    bank = settings.bankroll
    breaker = CircuitBreaker.from_settings(settings, bank)  # same rule as live (review 4 #4)
    rows = sorted(result.rows, key=lambda r: (r.match.kickoff, r.match.match_id))
    for window in concurrency_windows(rows, lambda r: r.match.kickoff):
        if bank < settings.min_bet:
            strat.ruined = True
            break
        start, open_stake = bank, Decimal(0)
        breaker.update(window[0].match.kickoff, bank)
        halted = breaker.reason(window[0].match.kickoff) is not None
        pending: list[tuple[HistoricalMatch, int, str, Decimal, Decimal, float, float]] = []
        for row in window:
            m = row.match
            offers = best_soft_totals(m)
            if any(o is None for o in offers):
                continue
            p_over = row.p_over[model]
            sides = [(p_over, offers[0]), (1 - p_over, offers[1])]
            ev, side, p, (price, book) = max(
                (p * float(o[0]) - 1, i, p, o) for i, (p, o) in enumerate(sides) if o is not None
            )
            if ev < settings.min_ev:
                continue
            market_p = shin_devig(m.pre_ou25[book])[side]
            stake = _room(
                size_ev_bet(
                    ExpectedValue(p, market_p, price, ev, p - market_p), settings, bankroll=start
                ).stake,
                start,
                open_stake,
                settings,
            )
            if halted and stake > 0:
                strat.halted_flags += 1
                stake = Decimal(0)
            if stake <= 0:
                strat.flagged_zero_stake += 1
                continue
            open_stake += stake
            pending.append((m, side, book, price, stake, p, ev))
        for m, side, book, price, stake, p, ev in pending:
            bank = _record(strat, m, side, book, price, stake, p, ev, bank, start)
    return strat


def replay_totals_naive(result: TotalsResult, settings: ArbForgeSettings) -> StrategyResult:
    """Naive baseline: flat 1% on the side Pinnacle favours, at the best soft
    price, within the same concurrency windows."""
    strat = StrategyResult(name="totals_favourite_flat", starting_bankroll=settings.bankroll)
    bank = settings.bankroll
    rows = sorted(result.rows, key=lambda r: (r.match.kickoff, r.match.match_id))
    for window in concurrency_windows(rows, lambda r: r.match.kickoff):
        if bank < settings.min_bet:
            strat.ruined = True
            break
        start, open_stake = bank, Decimal(0)
        flat = max(floor_to_step(Decimal("0.01") * start, settings.stake_step), settings.min_bet)
        pending: list[tuple[HistoricalMatch, int, str, Decimal, Decimal, float]] = []
        for row in window:
            m = row.match
            offers = best_soft_totals(m)
            p_over = market_over(m)
            if p_over is None or any(o is None for o in offers):
                continue
            side = 0 if p_over >= 0.5 else 1
            offer = offers[side]
            assert offer is not None
            price, book = offer
            stake = _room(flat, start, open_stake, settings)
            if stake <= 0:
                continue
            open_stake += stake
            pending.append((m, side, book, price, stake, p_over if side == 0 else 1 - p_over))
        for m, side, book, price, stake, p in pending:
            bank = _record(strat, m, side, book, price, stake, p, 0.0, bank, start)
    return strat

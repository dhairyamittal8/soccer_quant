"""Chronological paper-betting replay over historical odds.

For each test-fold match, in kickoff order:

1. The strategy's probabilities come from a walk-forward model, or from the
   Pinnacle-consensus method the live scanner uses (`consensus_ev`).
2. Only **soft books** are bettable (`history.SOFT_BOOKS`; Pinnacle is
   reference only). The best pre-closing price is taken per outcome, and at
   most one bet per match: the highest EV, if it clears `min_ev`.
3. The stake uses the live sizing code (`sizing.size_ev_bet`) against the
   *current* paper bankroll: 0.25 Kelly, 5% cap, step rounding, min bet.
4. The bet is settled, and CLV is recorded two ways: `clv`, the EV at the
   Pinnacle no-vig *closing* probability (`p_close * price - 1`, the standard
   "did we beat the close" test), and `price_clv`, `price / same-book
   closing price - 1` where that book's closing price exists.

The naive betting baseline (`favourite_flat`) backs the Pinnacle favourite at
the best soft price, flat 1% of bankroll on every match. A strategy that
can't beat it isn't earning its complexity (ADR-0004's "honest baseline").
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.models.history import SOFT_BOOKS, HistoricalMatch
from soccer_quant.arbforge.models.walkforward import Probs, market_probs
from soccer_quant.arbforge.scanner.ev import shin_devig
from soccer_quant.arbforge.sizing import floor_to_step, size_arb, size_ev_bet
from soccer_quant.arbforge.sizing.breaker import CircuitBreaker
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.risk.metrics import maximum_drawdown

_ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class BetRecord:
    match_id: str
    kickoff: datetime
    outcome: int
    book: str
    price: Decimal
    stake: Decimal
    probability: float
    expected_value: float
    clv: float | None
    price_clv: float | None
    won: bool
    pnl: Decimal
    bankroll_after: Decimal
    sized_on: Decimal | None = None
    """Bankroll the stake was sized against (the window's starting bankroll)."""


@dataclass(frozen=True, slots=True)
class Segment:
    """A strategy's bets restricted to one league (or other key)."""

    key: str
    n_bets: int
    staked: Decimal
    pnl: Decimal
    avg_clv: float | None

    @property
    def roi(self) -> float | None:
        return float(self.pnl / self.staked) if self.staked > 0 else None

    @property
    def small_sample(self) -> bool:
        return self.n_bets < SMALL_SEGMENT


SMALL_SEGMENT = 30
"""Segments with fewer bets are flagged as too small to read (CLAUDE.md rule 8)."""


def league_of(bet: BetRecord) -> str:
    """League code from `HistoricalMatch.match_id` (`league:date:home:away`)."""
    return bet.match_id.split(":", 1)[0]


@dataclass(slots=True)
class StrategyResult:
    name: str
    starting_bankroll: Decimal
    bets: list[BetRecord] = field(default_factory=list)
    flagged_zero_stake: int = 0
    """Matches whose best EV cleared the threshold but sized to $0 (below min
    bet, no room, or halted)."""
    halted_flags: int = 0
    """Of those, flags zeroed by the drawdown circuit breaker."""
    ruined: bool = False

    @property
    def n_bets(self) -> int:
        return len(self.bets)

    @property
    def total_staked(self) -> Decimal:
        return sum((b.stake for b in self.bets), _ZERO)

    @property
    def pnl(self) -> Decimal:
        return sum((b.pnl for b in self.bets), _ZERO)

    @property
    def roi(self) -> float | None:
        staked = self.total_staked
        return float(self.pnl / staked) if staked > 0 else None

    @property
    def final_bankroll(self) -> Decimal:
        return self.bets[-1].bankroll_after if self.bets else self.starting_bankroll

    @property
    def equity_curve(self) -> list[Decimal]:
        return [self.starting_bankroll, *(b.bankroll_after for b in self.bets)]

    @property
    def max_drawdown(self) -> float:
        return maximum_drawdown([max(v, _ZERO) for v in self.equity_curve])

    @property
    def avg_clv(self) -> float | None:
        values = [b.clv for b in self.bets if b.clv is not None]
        return sum(values) / len(values) if values else None

    @property
    def clv_beat_rate(self) -> float | None:
        values = [b.clv for b in self.bets if b.clv is not None]
        return sum(v > 0 for v in values) / len(values) if values else None

    def segments(self, key: Callable[[BetRecord], str] = league_of) -> list[Segment]:
        """Per-segment (default: per-league) bets, staked, P&L and mean CLV,
        sorted by key. Losing segments are shown, not hidden."""
        groups: dict[str, list[BetRecord]] = {}
        for b in self.bets:
            groups.setdefault(key(b), []).append(b)
        out = []
        for k in sorted(groups):
            bets = groups[k]
            clvs = [b.clv for b in bets if b.clv is not None]
            out.append(
                Segment(
                    key=k,
                    n_bets=len(bets),
                    staked=sum((b.stake for b in bets), _ZERO),
                    pnl=sum((b.pnl for b in bets), _ZERO),
                    avg_clv=sum(clvs) / len(clvs) if clvs else None,
                )
            )
        return out

    def roi_with_slippage(self, slippage: float) -> float | None:
        """ROI if every bet had been filled at `price * (1 - slippage)`
        (floored just above 1.0), with the same stakes. This is a stress test:
        an edge that vanishes at 1-2% slippage is not a real edge."""
        if not 0.0 <= slippage < 1.0:
            raise ValueError("slippage must be in [0, 1)")
        staked = self.total_staked
        if staked <= 0:
            return None
        factor = Decimal(str(1.0 - slippage))
        floor = Decimal("1.01")
        pnl = sum(
            (
                b.stake * (max(b.price * factor, floor) - 1) if b.won else -b.stake
                for b in self.bets
            ),
            _ZERO,
        )
        return float(pnl / staked)

    def roi_interval(
        self, *, reps: int = 2000, seed: int = 0, level: float = 0.90
    ) -> tuple[float, float] | None:
        """Percentile bootstrap interval for ROI, resampling bets."""
        if self.n_bets < 2:
            return None
        rng = random.Random(seed)
        pnl = [float(b.pnl) for b in self.bets]
        stake = [float(b.stake) for b in self.bets]
        n = len(pnl)
        rois = []
        for _ in range(reps):
            idx = [rng.randrange(n) for _ in range(n)]
            s = sum(stake[i] for i in idx)
            rois.append(sum(pnl[i] for i in idx) / s if s else 0.0)
        rois.sort()
        lo = rois[int((1 - level) / 2 * reps)]
        hi = rois[min(reps - 1, int((1 + level) / 2 * reps))]
        return lo, hi

    def summary(self) -> dict[str, object]:
        ci = self.roi_interval()
        return {
            "strategy": self.name,
            "n_bets": self.n_bets,
            "flagged_zero_stake": self.flagged_zero_stake,
            "total_staked": str(self.total_staked),
            "pnl": str(self.pnl),
            "roi": self.roi,
            "roi_90ci": list(ci) if ci else None,
            "roi_at_2pct_slippage": self.roi_with_slippage(0.02),
            "final_bankroll": str(self.final_bankroll),
            "max_drawdown": self.max_drawdown,
            "avg_clv": self.avg_clv,
            "clv_beat_rate": self.clv_beat_rate,
            "ruined": self.ruined,
        }


def best_soft_prices(match: HistoricalMatch) -> list[tuple[Decimal, str] | None]:
    """Best pre-closing soft-book price and book per outcome (H, D, A)."""
    out: list[tuple[Decimal, str] | None] = []
    for i in range(3):
        offers = [(t[i], book) for book, t in match.pre_1x2.items() if book in SOFT_BOOKS]
        out.append(max(offers) if offers else None)
    return out


def line_shopping_value(
    bets: Sequence[BetRecord], matches: Sequence[HistoricalMatch]
) -> float | None:
    """Mean `price / median soft-book price - 1` over 1X2 bets with at least
    two soft quotes: how much of the replay's price comes from shopping across
    books rather than the model. With one US book live, this part is gone."""
    by_id = {m.match_id: m for m in matches}
    gains = []
    for b in bets:
        m = by_id.get(b.match_id)
        if m is None or not 0 <= b.outcome <= 2:
            continue
        quotes = sorted(t[b.outcome] for k, t in m.pre_1x2.items() if k in SOFT_BOOKS)
        if len(quotes) < 2:
            continue
        mid = len(quotes) // 2
        median = quotes[mid] if len(quotes) % 2 else (quotes[mid - 1] + quotes[mid]) / 2
        gains.append(float(b.price / median) - 1.0)
    return sum(gains) / len(gains) if gains else None


def _settle(
    result: StrategyResult,
    match: HistoricalMatch,
    outcome: int,
    price: Decimal,
    book: str,
    stake: Decimal,
    probability: float,
    ev: float,
    bankroll: Decimal,
    sized_on: Decimal | None = None,
) -> Decimal:
    won = match.outcome_index == outcome
    pnl = stake * (price - 1) if won else -stake
    bankroll += pnl
    close = market_probs(match, closing=True)
    same_book_close = match.close_1x2.get(book)
    result.bets.append(
        BetRecord(
            match_id=match.match_id,
            kickoff=match.kickoff,
            outcome=outcome,
            book=book,
            price=price,
            stake=stake,
            probability=probability,
            expected_value=ev,
            clv=close[outcome] * float(price) - 1 if close else None,
            price_clv=float(price / same_book_close[outcome] - 1) if same_book_close else None,
            won=won,
            pnl=pnl,
            bankroll_after=bankroll,
            sized_on=sized_on,
        )
    )
    return bankroll


CONCURRENCY_WINDOW = timedelta(hours=2)
"""Matches kicking off within this long of a window's first kickoff are
in play together: sized on the same bankroll and settled together."""


def concurrency_windows[
    T
](
    items: Sequence[T], kickoff: Callable[[T], datetime], width: timedelta = CONCURRENCY_WINDOW
) -> list[list[T]]:
    """Chronological groups of items whose kickoffs overlap in play (stable:
    items with equal kickoffs keep their input order)."""
    out: list[list[T]] = []
    start: datetime | None = None
    for item in sorted(items, key=kickoff):
        k = kickoff(item)
        if start is None or k - start >= width:
            out.append([])
            start = k
        out[-1].append(item)
    return out


@dataclass(frozen=True, slots=True)
class _Pending:
    match: HistoricalMatch
    outcome: int
    price: Decimal
    book: str
    stake: Decimal
    probability: float
    ev: float


def _within_room(
    stake: Decimal, start: Decimal, open_stake: Decimal, settings: ArbForgeSettings
) -> Decimal:
    """Open stakes in a window never exceed `max_open_fraction` of the
    bankroll they were sized on."""
    cap = Decimal(str(settings.max_open_fraction)) * start
    room = floor_to_step(cap - open_stake, settings.stake_step)
    allowed = min(stake, room)
    return allowed if allowed >= settings.min_bet else Decimal(0)


def replay_strategy(
    name: str,
    matches: Sequence[HistoricalMatch],
    probabilities: Callable[[HistoricalMatch], Probs | None],
    settings: ArbForgeSettings,
) -> StrategyResult:
    """Bets in one concurrency window are sized on the bankroll at the window
    start (total open stake <= that bankroll) and settled together. No bet is
    ever sized on the result of a match still in play."""
    result = StrategyResult(name=name, starting_bankroll=settings.bankroll)
    bankroll = settings.bankroll
    breaker = CircuitBreaker.from_settings(settings, bankroll)
    ordered = sorted(matches, key=lambda m: (m.kickoff, m.match_id))
    for window in concurrency_windows(ordered, lambda m: m.kickoff):
        if bankroll < settings.min_bet:
            result.ruined = True
            break
        start, open_stake, pending = bankroll, Decimal(0), []
        # Same circuit breaker as the live scanner, fed the window-start bankroll.
        breaker.update(window[0].kickoff, bankroll)
        halted = breaker.reason(window[0].kickoff) is not None
        for match in window:
            probs = probabilities(match)
            best = best_soft_prices(match)
            if probs is None or any(b is None for b in best):
                continue
            candidates = []
            for i, offer in enumerate(best):
                assert offer is not None
                price, book = offer
                candidates.append((probs[i] * float(price) - 1.0, i, price, book))
            ev, outcome, price, book = max(candidates)
            if ev < settings.min_ev:
                continue
            market_p = shin_devig(match.pre_1x2[book])[outcome]
            evaluation = ExpectedValue(
                model_probability=probs[outcome],
                market_probability=market_p,
                price=price,
                expected_value=ev,
                edge=probs[outcome] - market_p,
            )
            stake = _within_room(
                size_ev_bet(evaluation, settings, bankroll=start).stake, start, open_stake, settings
            )
            if halted and stake > 0:  # count only stakes the breaker removed
                result.halted_flags += 1
                stake = Decimal(0)
            if stake <= 0:
                result.flagged_zero_stake += 1
                continue
            open_stake += stake
            pending.append(_Pending(match, outcome, price, book, stake, probs[outcome], ev))
        for p in pending:
            bankroll = _settle(
                result,
                p.match,
                p.outcome,
                p.price,
                p.book,
                p.stake,
                p.probability,
                p.ev,
                bankroll,
                start,
            )
    return result


def replay_favourite_flat(
    matches: Sequence[HistoricalMatch],
    settings: ArbForgeSettings,
    *,
    flat_fraction: Decimal = Decimal("0.01"),
) -> StrategyResult:
    """Naive baseline: back the Pinnacle favourite at the best soft price, with
    a flat stake of 1% of the window's starting bankroll (at least the min bet),
    using the same concurrency windows as `replay_strategy`."""
    result = StrategyResult(name="favourite_flat", starting_bankroll=settings.bankroll)
    bankroll = settings.bankroll
    ordered = sorted(matches, key=lambda m: (m.kickoff, m.match_id))
    for window in concurrency_windows(ordered, lambda m: m.kickoff):
        if bankroll < settings.min_bet:
            result.ruined = True
            break
        start, open_stake, pending = bankroll, Decimal(0), []
        flat = max(floor_to_step(flat_fraction * start, settings.stake_step), settings.min_bet)
        for match in window:
            probs = market_probs(match)
            best = best_soft_prices(match)
            if probs is None or any(b is None for b in best):
                continue
            outcome = max(range(3), key=lambda i: probs[i])
            offer = best[outcome]
            assert offer is not None
            price, book = offer
            stake = _within_room(flat, start, open_stake, settings)
            if stake <= 0:
                continue
            open_stake += stake
            pending.append(
                _Pending(
                    match,
                    outcome,
                    price,
                    book,
                    stake,
                    probs[outcome],
                    probs[outcome] * float(price) - 1,
                )
            )
        for p in pending:
            bankroll = _settle(
                result,
                p.match,
                p.outcome,
                p.price,
                p.book,
                p.stake,
                p.probability,
                p.ev,
                bankroll,
                start,
            )
    return result


@dataclass(frozen=True, slots=True)
class ArbScan:
    matches: int
    arbs: int
    alive_after_rounding: int
    best_margin: float | None


def historical_arbs(matches: Sequence[HistoricalMatch], settings: ArbForgeSettings) -> ArbScan:
    """How often pre-closing soft-book 1X2 prices crossed into an arb, and how
    many of those survive $-rounding on the configured bankroll."""
    arbs = alive = 0
    best: float | None = None
    for m in matches:
        offers = best_soft_prices(m)
        if any(o is None for o in offers):
            continue
        prices = [o[0] for o in offers if o is not None]
        sizing = size_arb(prices, settings)
        if sizing.implied_sum < 1 and sizing.theoretical_margin >= settings.min_arb_margin:
            arbs += 1
            alive += int(sizing.alive)
            best = max(best or 0.0, sizing.theoretical_margin)
    return ArbScan(matches=len(matches), arbs=arbs, alive_after_rounding=alive, best_margin=best)


@dataclass(frozen=True, slots=True)
class BookSoftness:
    book: str
    prices: int
    mean_ev_at_close: float
    """Mean of `p_close * price - 1` over every 1X2 price the book posted
    (the margin a bettor pays on average, judged by the sharp close)."""
    positive_share: float
    """Share of its prices that were +EV against the Pinnacle no-vig close."""


def book_softness(matches: Sequence[HistoricalMatch]) -> list[BookSoftness]:
    """Rank soft books by how often their pre-closing prices beat the
    Pinnacle no-vig close: where edges actually come from."""
    acc: dict[str, list[float]] = {}
    for m in matches:
        close = market_probs(m, closing=True)
        if close is None:
            continue
        for book, triple in m.pre_1x2.items():
            if book not in SOFT_BOOKS:
                continue
            for i in range(3):
                acc.setdefault(book, []).append(close[i] * float(triple[i]) - 1.0)
    out = [
        BookSoftness(
            book=book,
            prices=len(vals),
            mean_ev_at_close=sum(vals) / len(vals),
            positive_share=sum(v > 0 for v in vals) / len(vals),
        )
        for book, vals in acc.items()
        if vals
    ]
    return sorted(out, key=lambda b: b.positive_share, reverse=True)

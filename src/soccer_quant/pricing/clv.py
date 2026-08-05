"""Closing Line Value (CLV): how a signal-time price compares to the
closing line for the same book and runner.

`docs/ARCHITECTURE.md` §7: "Closing Line Value tracking. CLV -- not
short-run P&L -- is the primary metric of whether the system has genuine
edge, because P&L variance over any realistic sample size is dominated by
variance, not skill." §8.6 assigns the backtest engine responsibility for
producing the signal-time price this compares against: "the backtest engine
... models bets against odds available at signal time, tracks CLV to
closing as a diagnostic, and does not assume closing-line prices were
achievable."

Built directly on `backtest.engine` (M5) rather than duplicating any of it:
this module's input is `PredictionOutcome`, whose `signal_time_quote`
already resolved -- honouring ADR-0010's point-in-time selection -- the
exact price and bookmaker a signal-time bet would have been placed against.
Nothing here re-derives that; a `price_unavailable` outcome (no eligible
signal-time quote) has nothing to track CLV from either, and is reported as
untracked rather than guessed at.

`schemas/odds.py`'s own docstring deliberately omits a stored "this is the
closing line" flag: "Closing price is derived -- the last observation
before kickoff -- rather than stored... CLV is central enough to the
platform's notion of edge (§7) that its input should have exactly one
definition." This module is that one definition. The kickoff cutoff comes
from the `MatchResult` the outcome was already evaluated against (M5's
`backtest.engine.evaluate` requires one to exist for every prediction it
scores), so no new repository dependency is introduced beyond the odds and
results repositories `evaluate` itself already takes.

**Same bookmaker, not a market-wide closing consensus.** A signal-time price
was quoted by one specific bookmaker; comparing it to a different
bookmaker's closing line would attribute that book's own margin or timing
to a price movement that never happened for the book the bet was actually
priced against. `market_odds.py`'s own module docstring places a
market-wide consensus view firmly in the feature store, not here, and
explicitly excludes CLV from it -- this module does not reintroduce one by
another name. The closing quote sought is therefore the latest `OddsQuote`
for the same fixture, runner, *and* bookmaker as the signal-time quote,
observed strictly before kickoff -- the same "strictly before" boundary
ADR-0010 uses for signal-time eligibility, applied to the other end of the
price series.

CLV is reported at the raw-price level, mirroring `expected_value.py`'s own
rule that payout-relevant comparisons use the quoted price, not a de-vigged
one: `clv = signal_price / closing_price - 1`. Positive means the bettor
got a better (longer) price than the market settled on by kickoff -- the
line moved their way after they bet, the textbook definition of "beating
the closing line", and the reason CLV predicts long-run edge better than
any single bet's settled outcome. The paired implied probabilities
(`1 / price`) are kept alongside for readability; they carry the same sign
by construction, not a second, competing definition of CLV.

This module resolves and aggregates CLV from already-evaluated outcomes. It
does not settle bets, compute P&L, or size stakes -- that is Commit 4 and
M12's own scope.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from soccer_quant.backtest.engine import PredictionOutcome
from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import DecimalOdds, UtcDatetime
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository


@dataclass(frozen=True, slots=True)
class ClosingLineValue:
    """One prediction's signal-time price compared to the closing line."""

    prediction: Prediction
    closing_quote: OddsQuote
    """The latest same-bookmaker quote observed strictly before kickoff."""
    signal_price: DecimalOdds
    closing_price: DecimalOdds
    clv: float
    """`signal_price / closing_price - 1`. Positive: the bettor's price was
    better than the closing line ("beat the close"). Negative: the closing
    line settled at a better price than the bettor got -- the market moved
    against the bet's timing, not just its selection."""
    signal_implied_probability: float
    closing_implied_probability: float


@dataclass(frozen=True, slots=True)
class ClvSummary:
    """Aggregated CLV over a set of evaluated outcomes."""

    tracked: tuple[ClosingLineValue, ...]
    untracked_count: int
    """Outcomes excluded: no signal-time price (`price_unavailable`), or no
    same-bookmaker quote observed before kickoff to serve as the close."""
    mean_clv: float
    positive_clv_rate: float
    """Fraction of tracked outcomes with `clv > 0` -- beat the closing line.
    `0.0` when nothing was tracked, the same "no data, not negative" reading
    `backtest.engine`'s own zero-prediction metrics use."""

    @property
    def tracked_count(self) -> int:
        return len(self.tracked)


def _closing_quote(
    outcome: PredictionOutcome,
    *,
    kickoff_utc: UtcDatetime,
    odds: RecordRepository[OddsQuote],
) -> OddsQuote | None:
    """The latest quote for the outcome's fixture, runner, and signal-time
    bookmaker observed strictly before kickoff, or `None` if none exists.

    Retrospective, not point-in-time: CLV is computed after the fixture has
    been fully ingested, so `iter_records` reads without a `known_at`
    cutoff -- the same "everything known now" reading `evaluate()` itself
    uses to resolve the actual outcome, not the prediction-time-relative
    cutoff `_signal_time_quote` uses.
    """
    signal_quote = outcome.signal_time_quote
    if signal_quote is None:
        return None
    prediction = outcome.prediction
    candidates = [
        quote
        for quote in odds.iter_records()
        if quote.fixture_id == prediction.fixture_id
        and quote.runner == prediction.runner
        and quote.bookmaker == signal_quote.bookmaker
        and quote.observed_at < kickoff_utc
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda quote: quote.observed_at)


def _closing_line_value(outcome: PredictionOutcome, closing_quote: OddsQuote) -> ClosingLineValue:
    signal_quote = outcome.signal_time_quote
    assert signal_quote is not None  # caller only reaches here when it is set
    signal_price = float(signal_quote.price)
    closing_price = float(closing_quote.price)
    return ClosingLineValue(
        prediction=outcome.prediction,
        closing_quote=closing_quote,
        signal_price=signal_quote.price,
        closing_price=closing_quote.price,
        clv=signal_price / closing_price - 1.0,
        signal_implied_probability=1.0 / signal_price,
        closing_implied_probability=1.0 / closing_price,
    )


def track_closing_line_value(
    outcomes: Iterable[PredictionOutcome],
    *,
    odds: RecordRepository[OddsQuote],
    results: RecordRepository[MatchResult],
) -> ClvSummary:
    """Resolve and aggregate Closing Line Value for a set of evaluated outcomes.

    Args:
        outcomes: `PredictionOutcome`s from `backtest.engine.evaluate` --
            reused as-is, not recomputed.
        odds: Silver odds repository. The same one `evaluate` was given;
            queried here for each outcome's closing (pre-kickoff, same
            bookmaker) quote rather than its signal-time one.
        results: Silver match-result repository. Supplies the fixture's
            `kickoff_utc`, the closing cutoff ADR-0010 and `schemas/odds.py`
            both define CLV's closing price against.

    Returns:
        A `ClvSummary` with one `ClosingLineValue` per outcome that had both
        a signal-time price and a resolvable closing quote, plus a count of
        outcomes that had neither and the aggregate mean CLV / beat-the-close
        rate over what was tracked.

    Raises:
        RecordNotFoundError: If an outcome's fixture has no result in
            `results` -- the same failure `evaluate()` itself raises for a
            missing result, since every outcome passed in must have already
            been produced by it.
    """
    tracked: list[ClosingLineValue] = []
    untracked = 0
    for outcome in outcomes:
        result_id = derive_canonical_id(EntityType.MATCH_RESULT, outcome.prediction.fixture_id)
        result = results.require(result_id)
        closing_quote = _closing_quote(outcome, kickoff_utc=result.kickoff_utc, odds=odds)
        if closing_quote is None:
            untracked += 1
            continue
        tracked.append(_closing_line_value(outcome, closing_quote))

    if tracked:
        mean_clv = sum(value.clv for value in tracked) / len(tracked)
        positive_rate = sum(1 for value in tracked if value.clv > 0.0) / len(tracked)
    else:
        mean_clv = 0.0
        positive_rate = 0.0

    return ClvSummary(
        tracked=tuple(tracked),
        untracked_count=untracked,
        mean_clv=mean_clv,
        positive_clv_rate=positive_rate,
    )

"""Settlement: resolving a `Prediction`'s runner against the actual match
result and computing the return on a staked bet.

ADR-0003 / `ARCHITECTURE.md` §6.1: v1 prices three markets -- Match Winner,
Over/Under 2.5, and Both Teams To Score -- and every one of them settles
`SettlementRule.WIN_LOSE`: Match Winner and BTTS by definition, Over/Under
only because 2.5 is v1's sole line and a half line cannot push
(`core.markets._line_settlement_rule`'s own worked reasoning). Asian
Handicap's push/split and Draw No Bet's void are real `SettlementRule`
members the taxonomy already declares (M2), but nothing in v1's market
scope produces them, so this module settles `WIN_LOSE` only and fails
loudly -- rather than guessing at a payout -- if it is ever asked to settle
a runner whose market resolves some other way. Widening this to the other
`SettlementRule` values is real work for the milestone that actually prices
Asian Handicap or Draw No Bet, not a speculative branch added ahead of a
market this platform does not yet quote.

Two checks enforce that boundary, deliberately kept separate:

- `Market.phase is MarketPhase.V1` rejects Asian Handicap and Draw No Bet
  outright, even though a specific *line* on either can itself reduce to
  `WIN_LOSE` (a half-integer Asian Handicap line, for instance) -- phase is
  the market-scope boundary ADR-0003 actually draws, so this module reads
  it from the taxonomy rather than re-deriving "which markets are v1" from
  a hand-written type list that could drift from `core.markets`.
- `Market.settlement_rule is SettlementRule.WIN_LOSE` rejects a v1 runner
  fed a line outside what this module can settle (a whole-number or
  quarter-number Over/Under total, say), even though no v1 pricing surface
  ever produces one today -- the same defensive, values-not-assumptions
  posture `overround._require_book` and `expected_value.expected_values`
  already take against malformed input.

Outcome resolution reuses `core.types.Score`'s own `total_goals` and
`both_teams_scored` properties, each already documented there as "the
quantity [this market] settles against" -- this module does not re-derive
either from `MatchResult.full_time` by hand.

`settle_outcome`/`settle_outcomes` build directly on `backtest.engine`
(M5) and `pricing.clv` (M11 commit 3): a `PredictionOutcome`'s
`signal_time_quote` is the same ADR-0010 signal-time price CLV compares to
the close, reused here as the price a bet actually executes at, and a
`price_unavailable` outcome is unsettleable for exactly the reason it is
untracked for CLV -- a bet that could not have been placed cannot be
settled either.

Stakes and returns are `Decimal`, not `float`, unlike `expected_value.py`'s
and `clv.py`'s probability/ratio outputs -- this module computes actual
money, where `Decimal`'s exactness is the point, not a stylistic
preference.

This module settles single bets at a caller-supplied stake. It does not
size that stake -- fractional Kelly and the rest of the staking policy
interface are M12's own scope, per `ARCHITECTURE.md` §7.1.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from soccer_quant.backtest.engine import PredictionOutcome
from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.markets import (
    BothTeamsToScoreRunner,
    BothTeamsToScoreSelection,
    MarketPhase,
    MatchWinnerRunner,
    MatchWinnerSelection,
    OverUnderRunner,
    OverUnderSelection,
    Runner,
    SettlementRule,
)
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import DecimalOdds
from soccer_quant.data.schemas.fixture import MatchResult

_ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class SettledBet:
    """The result of settling one prediction, staked at one price."""

    prediction: Prediction
    price: DecimalOdds
    """The price the bet executed at."""
    stake: Decimal
    won: bool
    gross_return: Decimal
    """`stake * price` if `won`, else `0`."""
    profit: Decimal
    """`gross_return - stake`. Negative when the bet lost."""


@dataclass(frozen=True, slots=True)
class SettlementSummary:
    """Aggregated settlement over a set of evaluated outcomes."""

    settled: tuple[SettledBet, ...]
    unsettled_count: int
    """Outcomes with no signal-time price (`price_unavailable`) -- nothing
    to settle a bet at."""
    total_staked: Decimal
    total_profit: Decimal
    win_rate: float
    """Fraction of settled bets with `won`. `0.0` when nothing settled."""

    @property
    def settled_count(self) -> int:
        return len(self.settled)


def resolve_outcome(runner: Runner, result: MatchResult) -> bool:
    """Whether `runner`'s selection occurred in `result`'s full-time score.

    v1 markets only -- Match Winner, Over/Under, Both Teams To Score.

    Raises:
        DomainError: If `runner` is not one of the three v1 markets.
    """
    score = result.full_time
    if isinstance(runner, MatchWinnerRunner):
        if runner.selection is MatchWinnerSelection.HOME:
            return score.home > score.away
        if runner.selection is MatchWinnerSelection.AWAY:
            return score.away > score.home
        return score.home == score.away
    if isinstance(runner, OverUnderRunner):
        if runner.selection is OverUnderSelection.OVER:
            return score.total_goals > runner.line
        return score.total_goals < runner.line
    if isinstance(runner, BothTeamsToScoreRunner):
        if runner.selection is BothTeamsToScoreSelection.YES:
            return score.both_teams_scored
        return not score.both_teams_scored
    raise DomainError(
        "pricing.settlement resolves v1 markets only (Match Winner, Over/Under, "
        f"Both Teams To Score); got {runner.market.market_type.value!r}"
    )


def _settled_bet(
    prediction: Prediction, *, price: DecimalOdds, stake: Decimal, won: bool
) -> SettledBet:
    gross_return = stake * price if won else _ZERO
    return SettledBet(
        prediction=prediction,
        price=price,
        stake=stake,
        won=won,
        gross_return=gross_return,
        profit=gross_return - stake,
    )


def _require_positive_stake(stake: Decimal) -> None:
    if stake <= _ZERO:
        raise DomainError(f"stake must be positive, got {stake}")


def settle(
    prediction: Prediction,
    *,
    price: DecimalOdds,
    stake: Decimal,
    result: MatchResult,
) -> SettledBet:
    """Settle one prediction at `price`, staking `stake`, against `result`.

    Args:
        prediction: The prediction being settled. Its `runner` must belong
            to a v1-phase market that settles `WIN_LOSE`.
        price: The price the bet executed at -- typically a signal-time
            quote's `price` (ADR-0010), supplied by the caller rather than
            resolved here, since a `PredictionOutcome` carrying one only
            exists for Match Winner predictions today (`settle_outcome`
            covers that case directly).
        stake: The amount staked. Must be positive.
        result: The fixture's actual full-time result.

    Returns:
        The `SettledBet`.

    Raises:
        DomainError: If the prediction's market is not v1-phase, does not
            settle `WIN_LOSE`, or `stake` is not positive.
    """
    market = prediction.runner.market
    if market.phase is not MarketPhase.V1:
        raise DomainError(
            "pricing.settlement supports v1-phase markets only (Match Winner, "
            f"Over/Under, Both Teams To Score); {market.market_type.value!r} is "
            f"{market.phase.value!r}"
        )
    if market.settlement_rule is not SettlementRule.WIN_LOSE:
        raise DomainError(
            "pricing.settlement supports SettlementRule.WIN_LOSE only; "
            f"{market.market_type.value!r} resolves via "
            f"{market.settlement_rule.value!r}"
        )
    _require_positive_stake(stake)
    won = resolve_outcome(prediction.runner, result)
    return _settled_bet(prediction, price=price, stake=stake, won=won)


def settle_outcome(outcome: PredictionOutcome, *, stake: Decimal) -> SettledBet | None:
    """Settle a `backtest.engine.evaluate` outcome at its signal-time price.

    Every `PredictionOutcome` in practice carries a Match Winner prediction
    (`backtest.engine` evaluates no other market today), which always
    settles `WIN_LOSE` -- so this reuses `outcome.actual_outcome`, already
    resolved once by `evaluate()`, rather than resolving it again from a
    `MatchResult` this function is never given.

    Returns:
        `None` if `outcome.signal_time_quote` is `None` -- the same
        `price_unavailable` condition `pricing.clv.track_closing_line_value`
        treats as untracked: a bet that could not have been placed at a
        known price cannot be settled either.

    Raises:
        DomainError: If `stake` is not positive.
    """
    if outcome.signal_time_quote is None:
        return None
    _require_positive_stake(stake)
    return _settled_bet(
        outcome.prediction,
        price=outcome.signal_time_quote.price,
        stake=stake,
        won=bool(outcome.actual_outcome),
    )


def settle_outcomes(outcomes: Iterable[PredictionOutcome], *, stake: Decimal) -> SettlementSummary:
    """Settle every outcome at a flat `stake` and aggregate the result.

    Args:
        outcomes: `PredictionOutcome`s from `backtest.engine.evaluate`.
        stake: The flat amount staked on every settled bet. Must be
            positive.

    Returns:
        A `SettlementSummary` with one `SettledBet` per outcome that had a
        signal-time price, plus a count of the outcomes that did not and
        the aggregate total staked, total profit, and win rate over what
        was settled.

    Raises:
        DomainError: If `stake` is not positive.
    """
    _require_positive_stake(stake)
    settled: list[SettledBet] = []
    unsettled = 0
    for outcome in outcomes:
        bet = settle_outcome(outcome, stake=stake)
        if bet is None:
            unsettled += 1
            continue
        settled.append(bet)

    if settled:
        total_staked = sum((bet.stake for bet in settled), start=_ZERO)
        total_profit = sum((bet.profit for bet in settled), start=_ZERO)
        win_rate = sum(1 for bet in settled if bet.won) / len(settled)
    else:
        total_staked = _ZERO
        total_profit = _ZERO
        win_rate = 0.0

    return SettlementSummary(
        settled=tuple(settled),
        unsettled_count=unsettled,
        total_staked=total_staked,
        total_profit=total_profit,
        win_rate=win_rate,
    )

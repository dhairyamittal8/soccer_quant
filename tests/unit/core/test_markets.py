"""Tests for soccer_quant.core.markets.

Two properties are load-bearing and everything here defends one of them.

1. Illegal market/selection combinations must be *unrepresentable*, so that
   downstream code can stop re-checking them. Tests that assert a
   ValidationError are testing the guarantee the rest of the system relies on
   when it skips its own validation.
2. Settlement semantics must be expressible for all six markets now, because
   odds are keyed on this taxonomy from the first adapter and widening it
   later would mean re-keying ingested history (ADR-0003).
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import TypeAdapter, ValidationError

from soccer_quant.core.markets import (
    MARKET_IMPLEMENTATION_ORDER,
    V1_OVER_UNDER_LINE,
    AsianHandicapMarket,
    AsianHandicapRunner,
    BothTeamsToScoreMarket,
    BothTeamsToScoreRunner,
    BothTeamsToScoreSelection,
    CorrectScoreMarket,
    CorrectScoreRunner,
    DrawNoBetMarket,
    DrawNoBetRunner,
    Market,
    MarketPhase,
    MarketType,
    MatchWinnerMarket,
    MatchWinnerRunner,
    MatchWinnerSelection,
    OverUnderMarket,
    OverUnderRunner,
    OverUnderSelection,
    Runner,
    SettlementRule,
    TeamSelection,
)
from soccer_quant.core.types import Score

_runner_adapter: TypeAdapter[Runner] = TypeAdapter(Runner)
_market_adapter: TypeAdapter[Market] = TypeAdapter(Market)


class TestMarketScopeMatchesTheADR:
    def test_implementation_order_covers_every_market_exactly_once(self) -> None:
        # If a market is added to the enum without a place in the order, the
        # roadmap and the code have diverged.
        assert set(MARKET_IMPLEMENTATION_ORDER) == set(MarketType)
        assert len(MARKET_IMPLEMENTATION_ORDER) == len(set(MARKET_IMPLEMENTATION_ORDER))

    def test_implementation_order_is_exactly_the_order_adr_0003_fixed(self) -> None:
        assert MARKET_IMPLEMENTATION_ORDER == (
            MarketType.MATCH_WINNER,
            MarketType.OVER_UNDER,
            MarketType.BOTH_TEAMS_TO_SCORE,
            MarketType.ASIAN_HANDICAP,
            MarketType.DRAW_NO_BET,
            MarketType.CORRECT_SCORE,
        )

    def test_v1_surface_is_the_first_three_markets(self) -> None:
        v1_markets: list[Market] = [
            MatchWinnerMarket(),
            OverUnderMarket(line=V1_OVER_UNDER_LINE),
            BothTeamsToScoreMarket(),
        ]

        assert all(market.phase is MarketPhase.V1 for market in v1_markets)

    def test_handicap_and_draw_no_bet_are_deferred(self) -> None:
        assert AsianHandicapMarket(line=Decimal("-0.5")).phase is MarketPhase.LATER
        assert DrawNoBetMarket().phase is MarketPhase.LATER

    def test_correct_score_is_future_work(self) -> None:
        assert CorrectScoreMarket().phase is MarketPhase.FUTURE

    def test_the_v1_over_under_line_is_a_half_line(self) -> None:
        # 2.5 is chosen partly because a half line cannot be landed on
        # exactly, giving the simplest settlement of any total.
        assert OverUnderMarket(line=V1_OVER_UNDER_LINE).settlement_rule is SettlementRule.WIN_LOSE


class TestIllegalCombinationsAreUnrepresentable:
    def test_a_market_without_a_line_cannot_be_given_one(self) -> None:
        # "Both Teams To Score, line 2.5" is nonsense. The type has nowhere
        # to put it.
        with pytest.raises(ValidationError):
            BothTeamsToScoreRunner(
                selection=BothTeamsToScoreSelection.YES,
                line=Decimal("2.5"),  # type: ignore[call-arg]
            )

    def test_a_market_requiring_a_line_cannot_omit_it(self) -> None:
        with pytest.raises(ValidationError):
            OverUnderRunner(selection=OverUnderSelection.OVER)  # type: ignore[call-arg]

    def test_a_selection_from_another_market_is_rejected(self) -> None:
        # An "over" selection on a match-winner market is exactly the class of
        # bug a flat (market_type, line, selection) triple would let through.
        with pytest.raises(ValidationError):
            MatchWinnerRunner(selection=OverUnderSelection.OVER)  # type: ignore[arg-type]

    def test_draw_is_not_a_selection_on_a_two_way_market(self) -> None:
        # Draw No Bet has no draw selection — that is the entire point of the
        # market, and representing one would be a contradiction.
        with pytest.raises(ValidationError):
            DrawNoBetRunner(selection=MatchWinnerSelection.DRAW)  # type: ignore[arg-type]

    def test_correct_score_rejects_a_negative_scoreline(self) -> None:
        with pytest.raises(ValidationError):
            CorrectScoreRunner(selection=Score(home=-1, away=0))


class TestLineValidation:
    @pytest.mark.parametrize("line", ["0.25", "0.5", "0.75", "1", "2.5", "3.25"])
    def test_accepts_quarter_increments(self, line: str) -> None:
        assert OverUnderMarket(line=Decimal(line)).line == Decimal(line)

    @pytest.mark.parametrize("line", ["2.3", "0.1", "1.333"])
    def test_rejects_lines_off_the_quarter_grid(self, line: str) -> None:
        # Always a parsing error in practice — most often a decimal comma
        # mangled on the way in — and a line off the grid cannot settle under
        # any of the defined rules.
        with pytest.raises(ValidationError, match="quarter-goal increment"):
            OverUnderMarket(line=Decimal(line))

    @pytest.mark.parametrize("line", ["0", "-1", "-2.5"])
    def test_total_goals_lines_must_be_positive(self, line: str) -> None:
        # "Over -0.5 goals" is not a market.
        with pytest.raises(ValidationError):
            OverUnderMarket(line=Decimal(line))

    @pytest.mark.parametrize("line", ["0", "-0.25", "-1", "1.75"])
    def test_handicap_lines_may_be_zero_or_negative(self, line: str) -> None:
        # A level handicap is real, and the sign carries which side is giving
        # the start.
        assert AsianHandicapMarket(line=Decimal(line)).line == Decimal(line)

    def test_line_scale_is_fixed_so_equal_lines_compare_and_hash_alike(self) -> None:
        # A provider quoting "2.50" and another quoting "2.5" must produce one
        # market, not two — otherwise odds for one line scatter across two
        # keys and overround is computed over half a book.
        from_two_dp = OverUnderMarket(line=Decimal("2.50"))
        from_one_dp = OverUnderMarket(line=Decimal("2.5"))

        assert from_two_dp == from_one_dp
        assert hash(from_two_dp) == hash(from_one_dp)


class TestSettlementRules:
    @pytest.mark.parametrize("line", ["0", "1", "-1", "2"])
    def test_whole_lines_can_push(self, line: str) -> None:
        # The outcome can land exactly on the line, so a tie returns the stake.
        market = AsianHandicapMarket(line=Decimal(line))

        assert market.settlement_rule is SettlementRule.WIN_LOSE_PUSH

    @pytest.mark.parametrize("line", ["0.5", "-0.5", "2.5", "-1.5"])
    def test_half_lines_are_strictly_binary(self, line: str) -> None:
        market = AsianHandicapMarket(line=Decimal(line))

        assert market.settlement_rule is SettlementRule.WIN_LOSE

    @pytest.mark.parametrize("line", ["0.25", "-0.25", "0.75", "-1.75"])
    def test_quarter_lines_split_the_stake(self, line: str) -> None:
        # The reason a settled bet's return cannot be a single win/lose flag:
        # half the stake can win while the other half pushes.
        market = AsianHandicapMarket(line=Decimal(line))

        assert market.settlement_rule is SettlementRule.WIN_LOSE_SPLIT

    def test_draw_no_bet_voids_rather_than_losing(self) -> None:
        assert DrawNoBetMarket().settlement_rule is SettlementRule.WIN_LOSE_VOID

    @pytest.mark.parametrize(
        "market",
        [MatchWinnerMarket(), BothTeamsToScoreMarket(), CorrectScoreMarket()],
    )
    def test_three_way_and_binary_markets_settle_win_lose(self, market: Market) -> None:
        assert market.settlement_rule is SettlementRule.WIN_LOSE

    def test_over_under_settlement_follows_its_line(self) -> None:
        # Asian totals exist (2.0, 2.25), so Over/Under is not always binary
        # — it follows exactly the same rule as a handicap line.
        assert OverUnderMarket(line=Decimal("2")).settlement_rule is SettlementRule.WIN_LOSE_PUSH
        assert (
            OverUnderMarket(line=Decimal("2.25")).settlement_rule is SettlementRule.WIN_LOSE_SPLIT
        )


class TestRunners:
    def test_a_runner_reconstructs_its_market(self) -> None:
        # Pricing removes overround per market, so runners must be groupable
        # back onto the market they belong to.
        runner = OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER)

        assert runner.market == OverUnderMarket(line=Decimal("2.5"))

    def test_runners_on_one_market_group_together(self) -> None:
        over = OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER)
        under = OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.UNDER)
        other_line = OverUnderRunner(line=Decimal("3.5"), selection=OverUnderSelection.OVER)

        assert over.market == under.market
        assert over.market != other_line.market

    def test_runners_are_frozen_and_hashable(self) -> None:
        runner = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)

        assert {runner: Decimal("2.10")}[MatchWinnerRunner(selection=MatchWinnerSelection.HOME)]
        with pytest.raises(ValidationError):
            runner.selection = MatchWinnerSelection.AWAY  # type: ignore[misc]

    def test_asian_handicap_and_draw_no_bet_share_a_selection_type(self) -> None:
        # Both genuinely admit exactly home or away, so a shared type is
        # accurate rather than a shortcut.
        assert AsianHandicapRunner(line=Decimal("-0.5"), selection=TeamSelection.HOME)
        assert DrawNoBetRunner(selection=TeamSelection.AWAY)


class TestSerializationRoundTrip:
    """A stored odds quote must reload as the right market class, not a guess."""

    @pytest.mark.parametrize(
        "runner",
        [
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.UNDER),
            BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.NO),
            AsianHandicapRunner(line=Decimal("-0.25"), selection=TeamSelection.HOME),
            DrawNoBetRunner(selection=TeamSelection.AWAY),
            CorrectScoreRunner(selection=Score(home=2, away=1)),
        ],
    )
    def test_every_runner_round_trips_through_its_discriminator(self, runner: Runner) -> None:
        restored = _runner_adapter.validate_python(_runner_adapter.dump_python(runner))

        assert restored == runner
        assert type(restored) is type(runner)

    def test_every_market_round_trips_through_its_discriminator(self) -> None:
        market: Market = AsianHandicapMarket(line=Decimal("0.75"))

        restored = _market_adapter.validate_python(_market_adapter.dump_python(market))

        assert restored == market

    def test_an_unknown_market_type_is_rejected_at_the_boundary(self) -> None:
        # A provider inventing a market we do not model must fail loudly at
        # parse time rather than becoming a mistyped object three layers in.
        with pytest.raises(ValidationError):
            _runner_adapter.validate_python({"market_type": "first_goalscorer", "selection": "x"})

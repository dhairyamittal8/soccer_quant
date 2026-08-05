"""Tests for soccer_quant.pricing.settlement."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from soccer_quant.backtest.engine import PredictionOutcome
from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import (
    AsianHandicapRunner,
    BothTeamsToScoreRunner,
    BothTeamsToScoreSelection,
    DrawNoBetRunner,
    MatchWinnerRunner,
    MatchWinnerSelection,
    OverUnderRunner,
    OverUnderSelection,
    TeamSelection,
)
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.pricing.settlement import (
    resolve_outcome,
    settle,
    settle_outcome,
    settle_outcomes,
)

PREDICTION_TIME = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
KICKOFF = datetime(2026, 1, 1, 15, 0, tzinfo=UTC)


def _prediction(
    fixture_name: str,
    runner: object,
    *,
    fixture_id: Callable[[str], CanonicalId],
    probability: float = 0.5,
) -> Prediction:
    return Prediction(
        fixture_id=fixture_id(fixture_name),
        runner=runner,  # type: ignore[arg-type]
        model_version="test-v1",
        prediction_timestamp=PREDICTION_TIME,
        predicted_probability=probability,
        confidence=0.8,
        feature_set="elo_ratings",
        feature_set_version="v1",
    )


class TestResolveOutcomeMatchWinner:
    def test_home_selection_wins_on_home_win(
        self, make_match_result: Callable[..., MatchResult]
    ) -> None:
        result = make_match_result("fx-1", 2, 1)
        runner = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
        assert resolve_outcome(runner, result) is True

    def test_home_selection_loses_on_away_win(
        self, make_match_result: Callable[..., MatchResult]
    ) -> None:
        result = make_match_result("fx-1", 0, 1)
        runner = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
        assert resolve_outcome(runner, result) is False

    def test_away_selection_wins_on_away_win(
        self, make_match_result: Callable[..., MatchResult]
    ) -> None:
        result = make_match_result("fx-1", 0, 1)
        runner = MatchWinnerRunner(selection=MatchWinnerSelection.AWAY)
        assert resolve_outcome(runner, result) is True

    def test_draw_selection_wins_on_a_draw(
        self, make_match_result: Callable[..., MatchResult]
    ) -> None:
        result = make_match_result("fx-1", 1, 1)
        runner = MatchWinnerRunner(selection=MatchWinnerSelection.DRAW)
        assert resolve_outcome(runner, result) is True


class TestResolveOutcomeOverUnder:
    def test_over_wins_when_total_exceeds_the_line(
        self, make_match_result: Callable[..., MatchResult]
    ) -> None:
        result = make_match_result("fx-1", 2, 1)  # total 3
        runner = OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER)
        assert resolve_outcome(runner, result) is True

    def test_under_wins_when_total_is_below_the_line(
        self, make_match_result: Callable[..., MatchResult]
    ) -> None:
        result = make_match_result("fx-1", 1, 0)  # total 1
        runner = OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.UNDER)
        assert resolve_outcome(runner, result) is True

    def test_over_loses_when_total_is_below_the_line(
        self, make_match_result: Callable[..., MatchResult]
    ) -> None:
        result = make_match_result("fx-1", 0, 1)  # total 1
        runner = OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER)
        assert resolve_outcome(runner, result) is False


class TestResolveOutcomeBothTeamsToScore:
    def test_yes_wins_when_both_teams_score(
        self, make_match_result: Callable[..., MatchResult]
    ) -> None:
        result = make_match_result("fx-1", 1, 1)
        runner = BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.YES)
        assert resolve_outcome(runner, result) is True

    def test_no_wins_when_one_team_fails_to_score(
        self, make_match_result: Callable[..., MatchResult]
    ) -> None:
        result = make_match_result("fx-1", 2, 0)
        runner = BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.NO)
        assert resolve_outcome(runner, result) is True

    def test_yes_loses_when_one_team_fails_to_score(
        self, make_match_result: Callable[..., MatchResult]
    ) -> None:
        result = make_match_result("fx-1", 2, 0)
        runner = BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.YES)
        assert resolve_outcome(runner, result) is False


class TestResolveOutcomeRejectsNonV1Markets:
    def test_asian_handicap_is_rejected(
        self, make_match_result: Callable[..., MatchResult]
    ) -> None:
        result = make_match_result("fx-1", 1, 0)
        runner = AsianHandicapRunner(line=Decimal("-0.5"), selection=TeamSelection.HOME)
        with pytest.raises(DomainError):
            resolve_outcome(runner, result)

    def test_draw_no_bet_is_rejected(self, make_match_result: Callable[..., MatchResult]) -> None:
        result = make_match_result("fx-1", 1, 0)
        runner = DrawNoBetRunner(selection=TeamSelection.HOME)
        with pytest.raises(DomainError):
            resolve_outcome(runner, result)


class TestSettle:
    def test_a_winning_bet_returns_stake_times_price(
        self,
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        result = make_match_result("fx-1", 2, 0)
        prediction = _prediction(
            "fx-1", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), fixture_id=fixture_id
        )

        bet = settle(prediction, price=Decimal("2.00"), stake=Decimal("10"), result=result)

        assert bet.won is True
        assert bet.gross_return == Decimal("20.00")
        assert bet.profit == Decimal("10.00")

    def test_a_losing_bet_loses_the_stake(
        self,
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        result = make_match_result("fx-1", 0, 2)
        prediction = _prediction(
            "fx-1", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), fixture_id=fixture_id
        )

        bet = settle(prediction, price=Decimal("2.00"), stake=Decimal("10"), result=result)

        assert bet.won is False
        assert bet.gross_return == Decimal("0")
        assert bet.profit == Decimal("-10")

    def test_over_under_settles_correctly(
        self,
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        result = make_match_result("fx-1", 2, 1)  # total 3, over 2.5 wins
        prediction = _prediction(
            "fx-1",
            OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER),
            fixture_id=fixture_id,
        )

        bet = settle(prediction, price=Decimal("1.90"), stake=Decimal("5"), result=result)

        assert bet.won is True
        assert bet.gross_return == Decimal("9.50")

    def test_both_teams_to_score_settles_correctly(
        self,
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        result = make_match_result("fx-1", 1, 1)
        prediction = _prediction(
            "fx-1",
            BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.YES),
            fixture_id=fixture_id,
        )

        bet = settle(prediction, price=Decimal("1.85"), stake=Decimal("5"), result=result)

        assert bet.won is True
        assert bet.gross_return == Decimal("9.25")

    def test_asian_handicap_prediction_is_rejected(
        self,
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        result = make_match_result("fx-1", 1, 0)
        prediction = _prediction(
            "fx-1",
            AsianHandicapRunner(line=Decimal("-0.5"), selection=TeamSelection.HOME),
            fixture_id=fixture_id,
        )

        with pytest.raises(DomainError):
            settle(prediction, price=Decimal("2.00"), stake=Decimal("10"), result=result)

    def test_a_whole_number_over_under_line_is_rejected(
        self,
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        """A whole-number total (e.g. 2.0) resolves `WIN_LOSE_PUSH`, not
        `WIN_LOSE` -- v1 only ever prices the 2.5 line, but `settle` checks
        the taxonomy's own `settlement_rule` rather than assuming it."""
        result = make_match_result("fx-1", 1, 1)
        prediction = _prediction(
            "fx-1",
            OverUnderRunner(line=Decimal("2.0"), selection=OverUnderSelection.OVER),
            fixture_id=fixture_id,
        )

        with pytest.raises(DomainError):
            settle(prediction, price=Decimal("2.00"), stake=Decimal("10"), result=result)

    def test_draw_no_bet_prediction_is_rejected(
        self,
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        result = make_match_result("fx-1", 1, 0)
        prediction = _prediction(
            "fx-1", DrawNoBetRunner(selection=TeamSelection.HOME), fixture_id=fixture_id
        )

        with pytest.raises(DomainError):
            settle(prediction, price=Decimal("2.00"), stake=Decimal("10"), result=result)

    def test_a_zero_stake_is_rejected(
        self,
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        result = make_match_result("fx-1", 1, 0)
        prediction = _prediction(
            "fx-1", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), fixture_id=fixture_id
        )

        with pytest.raises(DomainError):
            settle(prediction, price=Decimal("2.00"), stake=Decimal("0"), result=result)

    def test_a_negative_stake_is_rejected(
        self,
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        result = make_match_result("fx-1", 1, 0)
        prediction = _prediction(
            "fx-1", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), fixture_id=fixture_id
        )

        with pytest.raises(DomainError):
            settle(prediction, price=Decimal("2.00"), stake=Decimal("-5"), result=result)


class TestSettleOutcome:
    def test_settles_at_the_signal_time_price(
        self,
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        prediction = _prediction(
            "fx-1", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), fixture_id=fixture_id
        )
        quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.50",
            PREDICTION_TIME,
        )
        outcome = PredictionOutcome(
            prediction=prediction,
            actual_outcome=1,
            signal_time_quote=quote,
            price_unavailable=False,
        )

        bet = settle_outcome(outcome, stake=Decimal("10"))

        assert bet is not None
        assert bet.won is True
        assert bet.price == Decimal("2.50")
        assert bet.gross_return == Decimal("25.00")

    def test_a_losing_outcome_settles_as_a_loss(
        self,
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        prediction = _prediction(
            "fx-1", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), fixture_id=fixture_id
        )
        quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.50",
            PREDICTION_TIME,
        )
        outcome = PredictionOutcome(
            prediction=prediction,
            actual_outcome=0,
            signal_time_quote=quote,
            price_unavailable=False,
        )

        bet = settle_outcome(outcome, stake=Decimal("10"))

        assert bet is not None
        assert bet.won is False
        assert bet.profit == Decimal("-10")

    def test_a_price_unavailable_outcome_is_unsettleable(
        self, fixture_id: Callable[[str], CanonicalId]
    ) -> None:
        prediction = _prediction(
            "fx-1", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), fixture_id=fixture_id
        )
        outcome = PredictionOutcome(
            prediction=prediction,
            actual_outcome=1,
            signal_time_quote=None,
            price_unavailable=True,
        )

        assert settle_outcome(outcome, stake=Decimal("10")) is None

    def test_a_zero_stake_is_rejected(
        self,
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        prediction = _prediction(
            "fx-1", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), fixture_id=fixture_id
        )
        quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.50",
            PREDICTION_TIME,
        )
        outcome = PredictionOutcome(
            prediction=prediction,
            actual_outcome=1,
            signal_time_quote=quote,
            price_unavailable=False,
        )

        with pytest.raises(DomainError):
            settle_outcome(outcome, stake=Decimal("0"))


class TestSettleOutcomes:
    def test_aggregates_profit_and_win_rate_over_settled_bets(
        self,
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        winning_prediction = _prediction(
            "fx-1", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), fixture_id=fixture_id
        )
        losing_prediction = _prediction(
            "fx-2", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), fixture_id=fixture_id
        )
        winning_quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.00",
            PREDICTION_TIME,
        )
        losing_quote = make_odds_quote(
            "fx-2",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "3.00",
            PREDICTION_TIME,
        )
        outcomes = [
            PredictionOutcome(
                prediction=winning_prediction,
                actual_outcome=1,
                signal_time_quote=winning_quote,
                price_unavailable=False,
            ),
            PredictionOutcome(
                prediction=losing_prediction,
                actual_outcome=0,
                signal_time_quote=losing_quote,
                price_unavailable=False,
            ),
            PredictionOutcome(
                prediction=_prediction(
                    "fx-3",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    fixture_id=fixture_id,
                ),
                actual_outcome=1,
                signal_time_quote=None,
                price_unavailable=True,
            ),
        ]

        summary = settle_outcomes(outcomes, stake=Decimal("10"))

        assert summary.settled_count == 2
        assert summary.unsettled_count == 1
        assert summary.total_staked == Decimal("20")
        # +10 profit from fx-1 (won at 2.00), -10 from fx-2 (lost).
        assert summary.total_profit == Decimal("0")
        assert summary.win_rate == pytest.approx(0.5)

    def test_empty_input_yields_an_empty_summary(self) -> None:
        summary = settle_outcomes([], stake=Decimal("10"))

        assert summary.settled_count == 0
        assert summary.unsettled_count == 0
        assert summary.total_staked == Decimal("0")
        assert summary.total_profit == Decimal("0")
        assert summary.win_rate == 0.0

    def test_a_zero_stake_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            settle_outcomes([], stake=Decimal("0"))

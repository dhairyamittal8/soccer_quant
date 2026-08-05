"""Tests for soccer_quant.pricing.clv."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.backtest.engine import PredictionOutcome
from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.pricing.clv import track_closing_line_value

PREDICTION_TIME = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
KICKOFF = datetime(2026, 1, 1, 15, 0, tzinfo=UTC)


def _prediction(
    fixture_name: str,
    selection: MatchWinnerSelection,
    *,
    fixture_id: Callable[[str], CanonicalId],
    timestamp: datetime = PREDICTION_TIME,
    probability: float = 0.5,
) -> Prediction:
    return Prediction(
        fixture_id=fixture_id(fixture_name),
        runner=MatchWinnerRunner(selection=selection),
        model_version="test-v1",
        prediction_timestamp=timestamp,
        predicted_probability=probability,
        confidence=0.8,
        feature_set="elo_ratings",
        feature_set_version="v1",
    )


def _outcome(
    prediction: Prediction,
    signal_time_quote: OddsQuote | None,
    *,
    actual_outcome: int = 1,
) -> PredictionOutcome:
    return PredictionOutcome(
        prediction=prediction,
        actual_outcome=actual_outcome,
        signal_time_quote=signal_time_quote,
        price_unavailable=signal_time_quote is None,
    )


class TestClvCalculation:
    def test_a_price_that_shortened_by_kickoff_gives_positive_clv(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        # Bettor gets 2.50 pre-match; the market shortens to 2.00 by
        # kickoff -- the bettor's price was better than the close.
        results.add_all([make_match_result("fx-1", 2, 1, kickoff_utc=KICKOFF)])
        signal_quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.50",
            PREDICTION_TIME,
        )
        odds.add_all(
            [
                signal_quote,
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.00",
                    KICKOFF - timedelta(minutes=1),
                ),
            ]
        )
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, fixture_id=fixture_id)
        outcome = _outcome(prediction, signal_quote)

        summary = track_closing_line_value([outcome], odds=odds, results=results)

        assert summary.tracked_count == 1
        tracked = summary.tracked[0]
        assert tracked.closing_price == Decimal("2.00")
        assert tracked.clv == pytest.approx(2.50 / 2.00 - 1.0)
        assert tracked.clv > 0.0
        assert tracked.signal_implied_probability == pytest.approx(1.0 / 2.50)
        assert tracked.closing_implied_probability == pytest.approx(1.0 / 2.00)

    def test_a_price_that_lengthened_by_kickoff_gives_negative_clv(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 0, 0, kickoff_utc=KICKOFF)])
        signal_quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.00",
            PREDICTION_TIME,
        )
        odds.add_all(
            [
                signal_quote,
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.50",
                    KICKOFF - timedelta(minutes=1),
                ),
            ]
        )
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, fixture_id=fixture_id)
        outcome = _outcome(prediction, signal_quote)

        summary = track_closing_line_value([outcome], odds=odds, results=results)

        assert summary.tracked[0].clv == pytest.approx(2.00 / 2.50 - 1.0)
        assert summary.tracked[0].clv < 0.0

    def test_an_unchanged_price_gives_zero_clv(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 1, 0, kickoff_utc=KICKOFF)])
        signal_quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.00",
            PREDICTION_TIME,
        )
        odds.add_all([signal_quote])
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, fixture_id=fixture_id)
        outcome = _outcome(prediction, signal_quote)

        summary = track_closing_line_value([outcome], odds=odds, results=results)

        # The signal quote is itself the latest pre-kickoff quote, so it
        # doubles as its own closing price.
        assert summary.tracked[0].clv == pytest.approx(0.0)


class TestClosingQuoteSelection:
    def test_the_latest_quote_before_kickoff_is_selected(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 2, 0, kickoff_utc=KICKOFF)])
        signal_quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.50",
            PREDICTION_TIME,
        )
        odds.add_all(
            [
                signal_quote,
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.20",
                    KICKOFF - timedelta(hours=2),
                ),
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.05",
                    KICKOFF - timedelta(minutes=10),
                ),
            ]
        )
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, fixture_id=fixture_id)
        outcome = _outcome(prediction, signal_quote)

        summary = track_closing_line_value([outcome], odds=odds, results=results)

        assert summary.tracked[0].closing_price == Decimal("2.05")

    def test_quotes_at_or_after_kickoff_are_excluded(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 2, 0, kickoff_utc=KICKOFF)])
        signal_quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.50",
            PREDICTION_TIME,
        )
        odds.add_all(
            [
                signal_quote,
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "1.50",
                    KICKOFF,
                ),
            ]
        )
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, fixture_id=fixture_id)
        outcome = _outcome(prediction, signal_quote)

        summary = track_closing_line_value([outcome], odds=odds, results=results)

        # The at-kickoff quote must not be treated as closing; the signal
        # quote is the only eligible one left, so it stands as its own close.
        assert summary.tracked[0].closing_price == Decimal("2.50")

    def test_a_different_bookmakers_quote_is_not_used_as_the_close(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 2, 0, kickoff_utc=KICKOFF)])
        signal_quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.50",
            PREDICTION_TIME,
            bookmaker="BookA",
        )
        odds.add_all(
            [
                signal_quote,
                # A much better closing price, but from a different book --
                # must not be attributed to the bet placed with BookA.
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "1.10",
                    KICKOFF - timedelta(minutes=5),
                    bookmaker="BookB",
                ),
            ]
        )
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, fixture_id=fixture_id)
        outcome = _outcome(prediction, signal_quote)

        summary = track_closing_line_value([outcome], odds=odds, results=results)

        assert summary.tracked[0].closing_price == Decimal("2.50")
        assert summary.tracked[0].closing_quote.bookmaker == "BookA"

    def test_a_different_runners_quote_is_not_used_as_the_close(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 2, 0, kickoff_utc=KICKOFF)])
        signal_quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.50",
            PREDICTION_TIME,
        )
        odds.add_all(
            [
                signal_quote,
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.AWAY),
                    "1.50",
                    KICKOFF - timedelta(minutes=5),
                ),
            ]
        )
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, fixture_id=fixture_id)
        outcome = _outcome(prediction, signal_quote)

        summary = track_closing_line_value([outcome], odds=odds, results=results)

        assert summary.tracked[0].closing_price == Decimal("2.50")


class TestUntrackedOutcomes:
    def test_a_price_unavailable_outcome_is_untracked(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 1, 0, kickoff_utc=KICKOFF)])
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, fixture_id=fixture_id)
        outcome = _outcome(prediction, signal_time_quote=None)

        summary = track_closing_line_value([outcome], odds=odds, results=results)

        assert summary.tracked_count == 0
        assert summary.untracked_count == 1
        assert summary.mean_clv == 0.0
        assert summary.positive_clv_rate == 0.0

    def test_no_pre_kickoff_quote_at_all_is_untracked(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        # A signal quote observed at or after the kickoff cutoff itself
        # (a malformed input, but the fixture proves the code fails closed
        # rather than raising).
        results.add_all([make_match_result("fx-1", 1, 0, kickoff_utc=KICKOFF)])
        signal_quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.00",
            KICKOFF + timedelta(minutes=1),
        )
        odds.add_all([signal_quote])
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, fixture_id=fixture_id)
        outcome = _outcome(prediction, signal_quote)

        summary = track_closing_line_value([outcome], odds=odds, results=results)

        assert summary.tracked_count == 0
        assert summary.untracked_count == 1

    def test_a_missing_result_raises(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        signal_quote = make_odds_quote(
            "fx-1",
            MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            "2.00",
            PREDICTION_TIME,
        )
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, fixture_id=fixture_id)
        outcome = _outcome(prediction, signal_quote)

        with pytest.raises(RecordNotFoundError):
            track_closing_line_value([outcome], odds=odds, results=results)


class TestClvSummaryAggregation:
    def test_mean_clv_and_positive_rate_are_computed_over_tracked_outcomes_only(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all(
            [
                make_match_result("fx-1", 2, 0, kickoff_utc=KICKOFF),
                make_match_result("fx-2", 0, 0, kickoff_utc=KICKOFF),
                make_match_result("fx-3", 1, 1, kickoff_utc=KICKOFF),
            ]
        )

        # fx-1: positive CLV (2.50 -> 2.00).
        signal_1 = make_odds_quote(
            "fx-1", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "2.50", PREDICTION_TIME
        )
        # fx-2: negative CLV (2.00 -> 2.50).
        signal_2 = make_odds_quote(
            "fx-2", MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "2.00", PREDICTION_TIME
        )
        # fx-3: no signal-time price at all -- untracked.
        odds.add_all(
            [
                signal_1,
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.00",
                    KICKOFF - timedelta(minutes=1),
                ),
                signal_2,
                make_odds_quote(
                    "fx-2",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.50",
                    KICKOFF - timedelta(minutes=1),
                ),
            ]
        )

        outcomes = [
            _outcome(
                _prediction("fx-1", MatchWinnerSelection.HOME, fixture_id=fixture_id), signal_1
            ),
            _outcome(
                _prediction("fx-2", MatchWinnerSelection.HOME, fixture_id=fixture_id), signal_2
            ),
            _outcome(
                _prediction("fx-3", MatchWinnerSelection.HOME, fixture_id=fixture_id),
                signal_time_quote=None,
            ),
        ]

        summary = track_closing_line_value(outcomes, odds=odds, results=results)

        assert summary.tracked_count == 2
        assert summary.untracked_count == 1
        expected_mean = ((2.50 / 2.00 - 1.0) + (2.00 / 2.50 - 1.0)) / 2
        assert summary.mean_clv == pytest.approx(expected_mean)
        assert summary.positive_clv_rate == pytest.approx(0.5)

    def test_empty_input_yields_an_empty_summary(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
    ) -> None:
        summary = track_closing_line_value([], odds=odds, results=results)

        assert summary.tracked_count == 0
        assert summary.untracked_count == 0
        assert summary.mean_clv == 0.0
        assert summary.positive_clv_rate == 0.0

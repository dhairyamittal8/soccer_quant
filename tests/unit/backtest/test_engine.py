"""Tests for soccer_quant.backtest.engine."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from math import log

import pytest

from soccer_quant.backtest.engine import evaluate
from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository

PREDICTION_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
KICKOFF = datetime(2026, 1, 1, 15, 0, tzinfo=UTC)


def _prediction(
    fixture_name: str,
    selection: MatchWinnerSelection,
    probability: float,
    *,
    timestamp: datetime = PREDICTION_TIME,
    fixture_id: Callable[[str], CanonicalId],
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


class TestEvaluateOutcomes:
    def test_home_win_prediction_is_correct_when_home_scores_more(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 2, 1)])
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, 0.6, fixture_id=fixture_id)

        result = evaluate([prediction], odds=odds, results=results)

        assert result.predictions[0].actual_outcome == 1
        assert result.brier_score == pytest.approx((0.6 - 1.0) ** 2)

    def test_draw_prediction_is_correct_when_scores_are_equal(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 1, 1)])
        prediction = _prediction("fx-1", MatchWinnerSelection.DRAW, 0.3, fixture_id=fixture_id)

        result = evaluate([prediction], odds=odds, results=results)

        assert result.predictions[0].actual_outcome == 1

    def test_away_win_prediction_is_incorrect_when_home_wins(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 2, 0)])
        prediction = _prediction("fx-1", MatchWinnerSelection.AWAY, 0.25, fixture_id=fixture_id)

        result = evaluate([prediction], odds=odds, results=results)

        assert result.predictions[0].actual_outcome == 0

    def test_a_missing_result_raises(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, 0.6, fixture_id=fixture_id)

        with pytest.raises(RecordNotFoundError):
            evaluate([prediction], odds=odds, results=results)


class TestEvaluateMetrics:
    def test_brier_score_averages_squared_errors(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 2, 0), make_match_result("fx-2", 1, 1)])
        predictions = [
            _prediction("fx-1", MatchWinnerSelection.HOME, 0.7, fixture_id=fixture_id),
            _prediction("fx-2", MatchWinnerSelection.DRAW, 0.2, fixture_id=fixture_id),
        ]

        result = evaluate(predictions, odds=odds, results=results)

        expected = ((0.7 - 1.0) ** 2 + (0.2 - 1.0) ** 2) / 2
        assert result.brier_score == pytest.approx(expected)

    def test_log_loss_uses_clamped_probabilities(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        # A 1.0 probability on a correct outcome would otherwise be log(0).
        results.add_all([make_match_result("fx-1", 1, 0)])
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, 1.0, fixture_id=fixture_id)

        result = evaluate([prediction], odds=odds, results=results)

        assert result.log_loss > 0.0
        assert result.log_loss == pytest.approx(-log(1.0 - 1e-10), rel=1e-6)


class TestSignalTimeOdds:
    def test_latest_eligible_quote_is_selected(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 2, 0)])
        odds.add_all(
            [
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.0",
                    PREDICTION_TIME - timedelta(hours=2),
                ),
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "1.9",
                    PREDICTION_TIME - timedelta(minutes=5),
                ),
            ]
        )
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, 0.6, fixture_id=fixture_id)

        result = evaluate([prediction], odds=odds, results=results)

        assert result.predictions[0].signal_time_quote is not None
        assert result.predictions[0].signal_time_quote.price == Decimal("1.9")
        assert result.predictions[0].price_unavailable is False

    def test_quotes_at_or_after_prediction_time_are_excluded(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 2, 0)])
        odds.add_all(
            [
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.0",
                    PREDICTION_TIME,
                ),
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "1.9",
                    PREDICTION_TIME + timedelta(minutes=5),
                ),
            ]
        )
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, 0.6, fixture_id=fixture_id)

        result = evaluate([prediction], odds=odds, results=results)

        assert result.predictions[0].price_unavailable is True
        assert result.predictions[0].signal_time_quote is None

    def test_quotes_not_yet_known_at_prediction_time_are_excluded(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 2, 0)])
        late = PREDICTION_TIME + timedelta(hours=1)
        odds.add_all(
            [
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.0",
                    PREDICTION_TIME - timedelta(hours=1),
                    ingested_at=late,
                ),
            ]
        )
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, 0.6, fixture_id=fixture_id)

        result = evaluate([prediction], odds=odds, results=results)

        assert result.predictions[0].price_unavailable is True

    def test_only_quotes_for_the_same_runner_are_selected(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        results.add_all([make_match_result("fx-1", 2, 0)])
        odds.add_all(
            [
                make_odds_quote(
                    "fx-1",
                    MatchWinnerRunner(selection=MatchWinnerSelection.AWAY),
                    "4.0",
                    PREDICTION_TIME - timedelta(minutes=5),
                ),
            ]
        )
        prediction = _prediction("fx-1", MatchWinnerSelection.HOME, 0.6, fixture_id=fixture_id)

        result = evaluate([prediction], odds=odds, results=results)

        assert result.predictions[0].price_unavailable is True


class TestCalibrationCurve:
    def test_perfectly_calibrated_predictions_produce_matching_frequency(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        fixture_id: Callable[[str], CanonicalId],
    ) -> None:
        # 10 predictions at 0.5: outcomes should average near 0.5 over many
        # samples, but deterministically here we alternate win/loss.
        for i in range(10):
            results.add_all([make_match_result(f"fx-{i}", 2 if i % 2 == 0 else 0, 0)])
        predictions = [
            _prediction(f"fx-{i}", MatchWinnerSelection.HOME, 0.5, fixture_id=fixture_id)
            for i in range(10)
        ]

        result = evaluate(predictions, odds=odds, results=results)

        bin_5 = result.calibration_curve[5]
        assert bin_5.count == 10
        assert bin_5.mean_predicted_probability == pytest.approx(0.5)
        assert bin_5.actual_frequency == pytest.approx(0.5)

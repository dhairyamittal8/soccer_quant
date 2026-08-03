"""Tests for soccer_quant.core.predictions."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction

PREDICTION_TIME = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)


def _prediction(**overrides: Any) -> Prediction:
    values: dict[str, Any] = {
        "fixture_id": CanonicalId("fixture-1"),
        "runner": MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
        "model_version": "elo-v1",
        "prediction_timestamp": PREDICTION_TIME,
        "predicted_probability": 0.4,
        "confidence": 0.8,
        "feature_set": "elo_ratings",
        "feature_set_version": "v1",
    }
    return Prediction(**{**values, **overrides})


class TestPrediction:
    def test_fair_odds_are_derived_from_predicted_probability(self) -> None:
        prediction = _prediction()

        assert prediction.fair_odds == Decimal("2.5")

    def test_market_and_selection_remain_the_runner_components(self) -> None:
        prediction = _prediction()

        assert prediction.runner.market.market_type == "match_winner"
        assert prediction.runner.selection is MatchWinnerSelection.HOME

    def test_matching_explicit_fair_odds_are_accepted(self) -> None:
        prediction = _prediction(fair_odds=Decimal("2.5"))

        assert prediction.fair_odds == Decimal("2.5")

    def test_conflicting_explicit_fair_odds_are_rejected(self) -> None:
        with pytest.raises(ValidationError, match="fair_odds must equal"):
            _prediction(fair_odds=Decimal("2.4"))

    @pytest.mark.parametrize("probability", [0.0, -0.1, 1.1])
    def test_probability_must_be_strictly_positive_and_at_most_one(
        self, probability: float
    ) -> None:
        with pytest.raises(ValidationError):
            _prediction(predicted_probability=probability)

    def test_is_immutable(self) -> None:
        prediction = _prediction()

        with pytest.raises(ValidationError, match="frozen"):
            prediction.model_version = "changed"  # type: ignore[misc]

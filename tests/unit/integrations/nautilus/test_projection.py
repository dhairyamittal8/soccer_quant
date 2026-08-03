"""Tests for the ADR-0010 Nautilus prediction projection."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import (
    MatchWinnerRunner,
    MatchWinnerSelection,
    OverUnderRunner,
    OverUnderSelection,
)
from soccer_quant.core.predictions import Prediction
from soccer_quant.integrations.nautilus.projection import instrument_id_for, project_predictions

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


class TestInstrumentIdFor:
    def test_projection_is_deterministic_for_the_same_prediction(self) -> None:
        prediction = _prediction()

        assert instrument_id_for(prediction) == instrument_id_for(prediction)

    def test_different_selections_receive_different_instrument_ids(self) -> None:
        home = _prediction()
        away = _prediction(runner=MatchWinnerRunner(selection=MatchWinnerSelection.AWAY))

        assert instrument_id_for(home) != instrument_id_for(away)

    def test_the_projection_uses_the_synthetic_venue(self) -> None:
        projection = instrument_id_for(_prediction())

        assert projection.venue.value == "SYNTH"

    def test_non_match_winner_predictions_are_rejected_in_m5(self) -> None:
        prediction = _prediction(
            runner=OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER)
        )

        with pytest.raises(ValueError, match="Match Winner"):
            instrument_id_for(prediction)


class TestProjectPredictions:
    def test_projection_preserves_the_canonical_prediction(self) -> None:
        prediction = _prediction()

        projected = project_predictions([prediction])

        assert projected[0].prediction is prediction
        assert projected[0].instrument_id == instrument_id_for(prediction)

    def test_an_empty_catalog_projection_is_empty(self) -> None:
        assert project_predictions([]) == ()

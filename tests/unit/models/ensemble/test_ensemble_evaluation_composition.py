"""Unit-level proof that `EnsembleParameters.predict`'s output composes
with `models.evaluation` directly -- no adapter code needed between the
two, the same claim `test_m10_evaluation_integration.py` proves end to end
against real canonical schemas and a real backtest run. This file is the
fast, no-Feature-Store-no-odds-no-results version of that claim: hand-built
`EnsembleParameters`, one `predict`, fed straight into `models.evaluation
.match_winner_predictions` -- mirroring `tests/unit/models/gbm
/test_evaluation_composition.py`'s identical role for LightGBM.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.models.ensemble.model import EnsembleParameters
from soccer_quant.models.evaluation import match_winner_predictions
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities

KICKOFF = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)
PREDICTION_TIME = KICKOFF - timedelta(hours=2)


def _params() -> EnsembleParameters:
    return EnsembleParameters(
        source_names=("elo_baseline_v1", "lightgbm_v1"),
        weights={"elo_baseline_v1": (1.5, 0.5, 0.0), "lightgbm_v1": (2.0, 1.0, 0.0)},
        intercepts=(0.1, -0.2, 0.0),
    )


class TestEnsembleComposesWithMatchWinnerPredictions:
    def test_predict_output_feeds_directly_into_match_winner_predictions(self) -> None:
        params = _params()
        fixture_id = derive_canonical_id(EntityType.FIXTURE, "Arsenal-Chelsea")
        probabilities = params.predict(
            {
                "elo_baseline_v1": MatchWinnerProbabilities(home=0.55, draw=0.25, away=0.20),
                "lightgbm_v1": MatchWinnerProbabilities(home=0.60, draw=0.20, away=0.20),
            }
        )

        predictions = match_winner_predictions(
            fixture_id,
            probabilities,
            model_version="ensemble_v1",
            feature_set="ensemble_v1",
            feature_set_version="v1",
            prediction_timestamp=PREDICTION_TIME,
        )

        assert len(predictions) == 3
        assert {
            p.runner.selection for p in predictions if isinstance(p.runner, MatchWinnerRunner)
        } == {
            MatchWinnerSelection.HOME,
            MatchWinnerSelection.DRAW,
            MatchWinnerSelection.AWAY,
        }
        by_selection = {
            p.runner.selection: p for p in predictions if isinstance(p.runner, MatchWinnerRunner)
        }
        assert by_selection[MatchWinnerSelection.HOME].predicted_probability == probabilities.home
        assert by_selection[MatchWinnerSelection.DRAW].predicted_probability == probabilities.draw
        assert by_selection[MatchWinnerSelection.AWAY].predicted_probability == probabilities.away
        assert all(p.model_version == "ensemble_v1" for p in predictions)
        assert all(p.fixture_id == fixture_id for p in predictions)

    def test_a_near_zero_probability_still_survives_the_floor_at_prediction_construction(
        self,
    ) -> None:
        # An ensemble whose two sources sharply disagree can legitimately
        # push one category's softmax output to (near) zero;
        # Prediction.predicted_probability requires strictly greater than
        # 0 -- match_winner_predictions floors it, the same guard every
        # other source's own predictions rely on
        # (models.evaluation._MIN_PREDICTED_PROBABILITY).
        params = EnsembleParameters(
            source_names=("a",),
            weights={"a": (40.0, -40.0, 0.0)},
            intercepts=(0.0, 0.0, 0.0),
        )
        fixture_id = derive_canonical_id(EntityType.FIXTURE, "Alpha-Omega")
        probabilities = params.predict(
            {"a": MatchWinnerProbabilities(home=0.99, draw=0.005, away=0.005)}
        )

        predictions = match_winner_predictions(
            fixture_id,
            probabilities,
            model_version="ensemble_v1",
            feature_set="ensemble_v1",
            feature_set_version="v1",
            prediction_timestamp=PREDICTION_TIME,
        )

        assert all(p.predicted_probability > 0.0 for p in predictions)

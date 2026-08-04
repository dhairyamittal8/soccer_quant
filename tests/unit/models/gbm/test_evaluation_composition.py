"""Unit-level proof that `LightGBMMatchWinnerModel.predict`'s output
composes with `models.evaluation` directly -- no adapter code needed
between the two, the same claim `test_m9_evaluation_integration.py` proves
end to end against real canonical schemas and a real backtest run. This
file is the fast, no-Feature-Store-no-odds-no-results version of that
claim: a hand-built `TrainingFrame`, one `fit`, one `predict`, fed straight
into `models.evaluation.match_winner_predictions`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.models.evaluation import match_winner_predictions
from soccer_quant.models.gbm.dataset import TrainingFrame, TrainingRow
from soccer_quant.models.gbm.model import fit

AS_OF = datetime(2026, 6, 1, tzinfo=UTC)
KICKOFF = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)
PREDICTION_TIME = KICKOFF - timedelta(hours=2)


def _training_frame() -> TrainingFrame:
    rows = [
        TrainingRow(
            fixture_id=derive_canonical_id(EntityType.FIXTURE, f"f{i}"),
            features={"elo_diff": float(i - 5)},
            label=(
                MatchWinnerSelection.HOME
                if i >= 7
                else MatchWinnerSelection.AWAY if i <= 3 else MatchWinnerSelection.DRAW
            ),
        )
        for i in range(10)
    ]
    return TrainingFrame(as_of=AS_OF, feature_names=("elo_diff",), rows=tuple(rows))


class TestLightGBMComposesWithMatchWinnerPredictions:
    def test_predict_output_feeds_directly_into_match_winner_predictions(self) -> None:
        model = fit(_training_frame(), num_boost_round=20, num_leaves=7, min_data_in_leaf=2, seed=5)
        fixture_id = derive_canonical_id(EntityType.FIXTURE, "Arsenal-Chelsea")
        probabilities = model.predict({"elo_diff": 4.0})

        predictions = match_winner_predictions(
            fixture_id,
            probabilities,
            model_version="lightgbm_v1",
            feature_set="lightgbm_v1",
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
        assert all(p.model_version == "lightgbm_v1" for p in predictions)
        assert all(p.fixture_id == fixture_id for p in predictions)

    def test_a_near_zero_probability_still_survives_the_floor_at_prediction_construction(
        self,
    ) -> None:
        # A lopsided synthetic fit can legitimately push one class's
        # softmax output to (near) zero; `Prediction.predicted_probability`
        # requires strictly greater than 0 -- match_winner_predictions
        # floors it, the same guard M6/M8's own sources rely on
        # (models.evaluation._MIN_PREDICTED_PROBABILITY).
        model = fit(_training_frame(), num_boost_round=50, num_leaves=7, min_data_in_leaf=2, seed=5)
        fixture_id = derive_canonical_id(EntityType.FIXTURE, "Alpha-Omega")
        probabilities = model.predict({"elo_diff": 20.0})  # far outside training range

        predictions = match_winner_predictions(
            fixture_id,
            probabilities,
            model_version="lightgbm_v1",
            feature_set="lightgbm_v1",
            feature_set_version="v1",
            prediction_timestamp=PREDICTION_TIME,
        )

        assert all(p.predicted_probability > 0.0 for p in predictions)

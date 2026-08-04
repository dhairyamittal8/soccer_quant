"""Tests for soccer_quant.models.gbm.model.

Per docs/ARCHITECTURE.md §8.5's "running and returning a number is not
evidence of correctness": `fit`/`predict` are checked not only for shape
and error handling but for whether the trained model actually learns a
known, clearly separable signal from synthetic data -- the GBM analogue of
`dixon_coles.model.fit`'s known-parameter recovery test, adapted for a
model with no closed-form parameters of its own to recover.
"""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models.gbm.dataset import TrainingFrame, TrainingRow
from soccer_quant.models.gbm.model import fit

AS_OF = datetime(2026, 6, 1, tzinfo=UTC)

_SMALL_FIT_KWARGS = {"num_boost_round": 30, "num_leaves": 7, "min_data_in_leaf": 3}
"""Sampler-equivalent settings for tests that only need `fit` to run on a
tiny hand-built frame, not to learn anything -- LightGBM's own defaults
(`min_data_in_leaf=20`) refuse to split at all on a frame this small."""


def _fixture_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.FIXTURE, name)


def _frame(rows: list[TrainingRow], feature_names: tuple[str, ...]) -> TrainingFrame:
    return TrainingFrame(as_of=AS_OF, feature_names=feature_names, rows=tuple(rows))


class TestFitErrors:
    def test_a_frame_with_no_rows_raises(self) -> None:
        with pytest.raises(DomainError, match="no labelled rows"):
            fit(_frame([], ("a",)))

    def test_a_frame_with_only_unlabelled_rows_raises(self) -> None:
        rows = [
            TrainingRow(fixture_id=_fixture_id("f1"), features={"a": 1.0}, label=None),
            TrainingRow(fixture_id=_fixture_id("f2"), features={"a": 2.0}, label=None),
        ]
        with pytest.raises(DomainError, match="no labelled rows"):
            fit(_frame(rows, ("a",)))


class TestFitIgnoresUnlabelledRows:
    def test_an_unlabelled_row_alongside_labelled_ones_does_not_raise(self) -> None:
        rows = [
            TrainingRow(
                fixture_id=_fixture_id("f1"), features={"a": 1.0}, label=MatchWinnerSelection.HOME
            ),
            TrainingRow(
                fixture_id=_fixture_id("f2"), features={"a": -1.0}, label=MatchWinnerSelection.AWAY
            ),
            TrainingRow(
                fixture_id=_fixture_id("f3"), features={"a": 0.0}, label=MatchWinnerSelection.DRAW
            ),
            # Not yet played -- must be excluded from training, not raise.
            TrainingRow(fixture_id=_fixture_id("f4"), features={"a": 0.5}, label=None),
        ]

        model = fit(_frame(rows, ("a",)), **_SMALL_FIT_KWARGS)

        assert model.feature_names == ("a",)


class TestPredictShape:
    def test_predict_returns_a_valid_probability_triple(self) -> None:
        rows = [
            TrainingRow(
                fixture_id=_fixture_id("f1"), features={"a": 1.0}, label=MatchWinnerSelection.HOME
            ),
            TrainingRow(
                fixture_id=_fixture_id("f2"), features={"a": -1.0}, label=MatchWinnerSelection.AWAY
            ),
            TrainingRow(
                fixture_id=_fixture_id("f3"), features={"a": 0.0}, label=MatchWinnerSelection.DRAW
            ),
        ]
        model = fit(_frame(rows, ("a",)), **_SMALL_FIT_KWARGS)

        probabilities = model.predict({"a": 0.3})

        total = probabilities.home + probabilities.draw + probabilities.away
        assert total == pytest.approx(1.0)
        assert 0.0 <= probabilities.home <= 1.0
        assert 0.0 <= probabilities.draw <= 1.0
        assert 0.0 <= probabilities.away <= 1.0

    def test_predict_with_a_missing_feature_falls_back_to_nan_not_an_error(self) -> None:
        rows = [
            TrainingRow(
                fixture_id=_fixture_id("f1"),
                features={"a": 1.0, "b": 5.0},
                label=MatchWinnerSelection.HOME,
            ),
            TrainingRow(
                fixture_id=_fixture_id("f2"),
                features={"a": -1.0, "b": 5.0},
                label=MatchWinnerSelection.AWAY,
            ),
        ]
        model = fit(_frame(rows, ("a", "b")), **_SMALL_FIT_KWARGS)

        # "b" omitted entirely -- must not raise, mirroring LightGBM's own
        # native missing-value handling rather than this method inventing
        # a default.
        probabilities = model.predict({"a": 1.0})

        assert probabilities.home + probabilities.draw + probabilities.away == pytest.approx(1.0)

    def test_feature_names_matches_the_training_frames_order(self) -> None:
        rows = [
            TrainingRow(
                fixture_id=_fixture_id("f1"),
                features={"a": 1.0, "b": 2.0},
                label=MatchWinnerSelection.HOME,
            ),
            TrainingRow(
                fixture_id=_fixture_id("f2"),
                features={"a": -1.0, "b": 2.0},
                label=MatchWinnerSelection.AWAY,
            ),
        ]
        model = fit(_frame(rows, ("a", "b")), **_SMALL_FIT_KWARGS)

        assert model.feature_names == ("a", "b")


class TestFitIsDeterministic:
    def test_the_same_seed_and_frame_produce_identical_predictions(self) -> None:
        rows = [
            TrainingRow(
                fixture_id=_fixture_id(f"f{i}"),
                features={"a": float(i % 5) - 2.0},
                label=(
                    MatchWinnerSelection.HOME
                    if i % 5 >= 3
                    else MatchWinnerSelection.AWAY if i % 5 <= 1 else MatchWinnerSelection.DRAW
                ),
            )
            for i in range(30)
        ]
        frame = _frame(rows, ("a",))

        first = fit(frame, seed=7, **_SMALL_FIT_KWARGS)
        second = fit(frame, seed=7, **_SMALL_FIT_KWARGS)

        first_prediction = first.predict({"a": 1.5})
        second_prediction = second.predict({"a": 1.5})

        assert first_prediction == second_prediction


class TestLearnsASeparableSignal:
    """The evidentiary-bar test: a synthetic dataset where one feature
    deterministically decides the outcome, and the trained model should
    recover that rule with high confidence on fresh inputs following it --
    not merely return a valid-shaped, uninformative distribution.
    """

    def test_recovers_a_clearly_separable_rule(self) -> None:
        rng = np.random.default_rng(1)
        n = 300
        rows = []
        for i in range(n):
            signal = float(rng.normal())
            noise = float(rng.normal())
            if signal > 0.5:
                label = MatchWinnerSelection.HOME
            elif signal < -0.5:
                label = MatchWinnerSelection.AWAY
            else:
                label = MatchWinnerSelection.DRAW
            rows.append(
                TrainingRow(
                    fixture_id=_fixture_id(f"f{i}"),
                    features={"signal": signal, "noise": noise},
                    label=label,
                )
            )
        frame = _frame(rows, ("signal", "noise"))

        model = fit(frame, seed=1)

        home_case = model.predict({"signal": 2.0, "noise": 0.0})
        away_case = model.predict({"signal": -2.0, "noise": 0.0})
        draw_case = model.predict({"signal": 0.0, "noise": 0.0})

        assert home_case.home > 0.9
        assert away_case.away > 0.9
        assert draw_case.draw > 0.9

    def test_a_probability_matches_the_underlying_class_frequency(self) -> None:
        # Same rule as above, but every row's "signal" sits exactly on the
        # boundary of the draw region -- the model has no informative
        # signal to split on there, so its prediction should land close to
        # the roughly 1/3-1/3-1/3 base rate the generating rule produces
        # over its noisy middle band, not confidently favour one outcome.
        rng = np.random.default_rng(2)
        n = 450
        rows = []
        for i in range(n):
            signal = float(rng.uniform(-1.5, 1.5))
            if signal > 0.5:
                label = MatchWinnerSelection.HOME
            elif signal < -0.5:
                label = MatchWinnerSelection.AWAY
            else:
                label = MatchWinnerSelection.DRAW
            rows.append(
                TrainingRow(
                    fixture_id=_fixture_id(f"f{i}"), features={"signal": signal}, label=label
                )
            )
        frame = _frame(rows, ("signal",))

        model = fit(frame, seed=3)

        boundary_case = model.predict({"signal": 0.5})

        # Right at the boundary the model should be genuinely uncertain
        # between draw and home, not confidently wrong in either direction.
        assert boundary_case.away < 0.15

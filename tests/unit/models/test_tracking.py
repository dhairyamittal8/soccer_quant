"""Tests for soccer_quant.models.tracking.

`track_training_run` has no model-specific behaviour of its own -- what is
under test is the bookkeeping contract: a `train_and_evaluate` callable's
success or failure produces exactly one correctly-shaped `ExperimentRun`,
recorded via the real `ExperimentTracker` contract (an in-memory fake
written to it, the same approach `tests/unit/experiment/test_experiment_ports.py`
uses), and a failure is neither swallowed nor left unrecorded.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC

import pytest

from soccer_quant.core.exceptions import DomainError, ExperimentRunError, ImmutabilityError
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.models.tracking import track_training_run


class InMemoryExperimentTracker:
    """A minimal `ExperimentTracker` fake, matching the same shape every
    other test suite in this repository defines locally."""

    def __init__(self) -> None:
        self._runs: dict[str, ExperimentRun] = {}

    def record(self, run: ExperimentRun) -> None:
        existing = self._runs.get(run.run_id)
        if existing is not None and existing != run:
            raise ImmutabilityError(
                f"experiment run {run.run_id!r} is already recorded with different "
                "contents; a run identifier must never be reused"
            )
        self._runs[run.run_id] = run

    def get(self, run_id: str) -> ExperimentRun | None:
        return self._runs.get(run_id)

    def require(self, run_id: str) -> ExperimentRun:
        run = self._runs.get(run_id)
        if run is None:
            raise ExperimentRunError(f"no experiment run recorded as {run_id!r}")
        return run

    def iter_runs(self, *, model_family: str | None = None) -> Iterator[ExperimentRun]:
        selected = [
            run
            for run in self._runs.values()
            if model_family is None or run.model_family == model_family
        ]
        yield from sorted(selected, key=lambda run: run.started_at)


@pytest.fixture
def tracker() -> InMemoryExperimentTracker:
    return InMemoryExperimentTracker()


class TestTrackTrainingRunSuccess:
    def test_a_successful_run_is_recorded_as_completed(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        result = track_training_run(
            tracker,
            run_id="run-1",
            model_family="dixon_coles",
            dataset_version_id="gold-2026-08-02",
            feature_set_version="v1",
            train_and_evaluate=lambda: {"brier_score": 0.21},
            config={"xi": 0.0018},
            random_seed=None,
        )

        recorded = tracker.require("run-1")
        assert recorded is result
        assert recorded.status is ExperimentStatus.COMPLETED
        assert recorded.model_family == "dixon_coles"
        assert recorded.dataset_version_id == "gold-2026-08-02"
        assert recorded.feature_set_version == "v1"
        assert recorded.config == {"xi": 0.0018}
        assert recorded.metrics == {"brier_score": 0.21}

    def test_the_returned_run_is_what_was_recorded(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        result = track_training_run(
            tracker,
            run_id="run-1",
            model_family="poisson",
            dataset_version_id="gold-1",
            feature_set_version="v1",
            train_and_evaluate=lambda: {},
        )

        assert tracker.get("run-1") == result

    def test_config_defaults_to_empty_when_not_given(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        # poisson.fit and elo_baseline.fit take no hyperparameters at all.
        track_training_run(
            tracker,
            run_id="run-1",
            model_family="poisson",
            dataset_version_id="gold-1",
            feature_set_version="v1",
            train_and_evaluate=lambda: {"log_loss": 0.9},
        )

        assert tracker.require("run-1").config == {}

    def test_random_seed_is_recorded_when_given(self, tracker: InMemoryExperimentTracker) -> None:
        track_training_run(
            tracker,
            run_id="run-1",
            model_family="lightgbm_match_winner",
            dataset_version_id="gold-1",
            feature_set_version="v1",
            train_and_evaluate=lambda: {},
            config={"num_leaves": 31},
            random_seed=42,
        )

        assert tracker.require("run-1").random_seed == 42

    def test_random_seed_defaults_to_none(self, tracker: InMemoryExperimentTracker) -> None:
        track_training_run(
            tracker,
            run_id="run-1",
            model_family="poisson",
            dataset_version_id="gold-1",
            feature_set_version="v1",
            train_and_evaluate=lambda: {},
        )

        assert tracker.require("run-1").random_seed is None

    def test_finished_at_is_not_before_started_at(self, tracker: InMemoryExperimentTracker) -> None:
        run = track_training_run(
            tracker,
            run_id="run-1",
            model_family="poisson",
            dataset_version_id="gold-1",
            feature_set_version="v1",
            train_and_evaluate=lambda: {},
        )

        assert run.finished_at >= run.started_at
        assert run.started_at.tzinfo is UTC


class TestTrackTrainingRunFailure:
    def test_a_failure_is_recorded_as_failed_with_empty_metrics(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        def _broken() -> dict[str, float]:
            raise DomainError("cannot fit a Poisson model with no match history")

        with pytest.raises(DomainError, match="no match history"):
            track_training_run(
                tracker,
                run_id="run-1",
                model_family="poisson",
                dataset_version_id="gold-1",
                feature_set_version="v1",
                train_and_evaluate=_broken,
            )

        recorded = tracker.require("run-1")
        assert recorded.status is ExperimentStatus.FAILED
        assert recorded.metrics == {}

    def test_a_failure_still_records_config_and_seed(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        def _broken() -> dict[str, float]:
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            track_training_run(
                tracker,
                run_id="run-1",
                model_family="lightgbm_match_winner",
                dataset_version_id="gold-1",
                feature_set_version="v1",
                train_and_evaluate=_broken,
                config={"num_leaves": 31},
                random_seed=7,
            )

        recorded = tracker.require("run-1")
        assert recorded.config == {"num_leaves": 31}
        assert recorded.random_seed == 7

    def test_the_original_exception_propagates_unchanged(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        class _CustomError(Exception):
            pass

        def _broken() -> dict[str, float]:
            raise _CustomError("specific failure")

        with pytest.raises(_CustomError, match="specific failure"):
            track_training_run(
                tracker,
                run_id="run-1",
                model_family="poisson",
                dataset_version_id="gold-1",
                feature_set_version="v1",
                train_and_evaluate=_broken,
            )


class TestTrackTrainingRunImmutability:
    def test_reusing_a_run_id_for_different_contents_raises(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        # track_training_run does not catch or reinterpret this -- it is
        # ExperimentTracker.record's own contract, propagated unchanged.
        track_training_run(
            tracker,
            run_id="run-1",
            model_family="poisson",
            dataset_version_id="gold-1",
            feature_set_version="v1",
            train_and_evaluate=lambda: {"brier_score": 0.2},
        )

        with pytest.raises(ImmutabilityError, match="never be reused"):
            track_training_run(
                tracker,
                run_id="run-1",
                model_family="poisson",
                dataset_version_id="gold-1",
                feature_set_version="v1",
                train_and_evaluate=lambda: {"brier_score": 0.4},
            )

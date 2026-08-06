"""Tests for soccer_quant.experiment.ports.

The interface has no behaviour of its own, so what is under test is the
*contract*, the same approach `tests/unit/data/storage/test_storage_ports.py`
takes for `DatasetVersionRepository`: an in-memory implementation is written
to it exactly, and these tests pin the parts a real Postgres backend will
have to reproduce.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from soccer_quant.core.exceptions import ExperimentRunError, ImmutabilityError
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus, ExperimentTracker

# ---------------------------------------------------------------------------
# In-memory implementation of the port under test.
#
# Lives here rather than in `src/` for the same reason
# `test_storage_ports.py`'s fakes do: this milestone's commit 1 scope is the
# interface, and shipping an in-memory backend as production code would have
# no production caller. The Postgres backend (ADR-0011) is designed against
# real data, not against a test double's shape.
# ---------------------------------------------------------------------------


class InMemoryExperimentTracker:
    """Registry of recorded training attempts."""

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


def run(
    *,
    run_id: str = "run-1",
    model_family: str = "lightgbm_match_winner",
    started_at: datetime = datetime(2026, 8, 6, 9, 0, tzinfo=UTC),
    finished_at: datetime | None = None,
    status: ExperimentStatus = ExperimentStatus.COMPLETED,
    dataset_version_id: str = "gold-2026-08-02",
    feature_set_version: str = "v1",
    num_leaves: int = 63,
    seed: int | None = 42,
    accuracy: float | None = 0.55,
) -> ExperimentRun:
    return ExperimentRun(
        run_id=run_id,
        model_family=model_family,
        started_at=started_at,
        finished_at=finished_at or started_at + timedelta(minutes=5),
        status=status,
        dataset_version_id=dataset_version_id,
        feature_set_version=feature_set_version,
        config={"num_leaves": num_leaves},
        random_seed=seed,
        metrics={"accuracy": accuracy} if accuracy is not None else {},
    )


class TestPortIsSatisfiable:
    def test_the_in_memory_implementation_satisfies_the_port(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        port: ExperimentTracker = tracker

        assert isinstance(port, ExperimentTracker)


class TestExperimentTrackerWrites:
    def test_recording_is_idempotent(self, tracker: InMemoryExperimentTracker) -> None:
        tracker.record(run())
        tracker.record(run())

        assert tracker.get("run-1") is not None

    def test_a_run_identifier_cannot_be_reused_for_different_contents(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        # A reusable run_id would let two different attempts disagree about
        # their own history while both claim reproducibility.
        tracker.record(run(num_leaves=63))

        with pytest.raises(ImmutabilityError, match="never be reused"):
            tracker.record(run(num_leaves=127))

    def test_a_failed_run_may_be_recorded_with_no_metrics(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        tracker.record(run(status=ExperimentStatus.FAILED, accuracy=None))

        recorded = tracker.require("run-1")

        assert recorded.status is ExperimentStatus.FAILED
        assert recorded.metrics == {}


class TestExperimentTrackerReads:
    def test_an_absent_run_reads_as_none(self, tracker: InMemoryExperimentTracker) -> None:
        assert tracker.get("does-not-exist") is None

    def test_requiring_an_absent_run_fails_loudly(self, tracker: InMemoryExperimentTracker) -> None:
        # A registry entry resolving its own experiment_run_id must fail at
        # the point the reference is found dangling, not three joins later.
        with pytest.raises(ExperimentRunError, match="does-not-exist"):
            tracker.require("does-not-exist")

    def test_requiring_a_present_run_returns_it(self, tracker: InMemoryExperimentTracker) -> None:
        tracker.record(run())

        assert tracker.require("run-1").run_id == "run-1"


class TestExperimentTrackerIteration:
    def test_iteration_is_ordered_oldest_first(self, tracker: InMemoryExperimentTracker) -> None:
        # A hyperparameter sweep must be reviewable in the order its trials
        # actually ran, or a drifting metric across the sweep is invisible.
        base = datetime(2026, 8, 6, 9, 0, tzinfo=UTC)
        tracker.record(run(run_id="third", started_at=base + timedelta(hours=2)))
        tracker.record(run(run_id="first", started_at=base))
        tracker.record(run(run_id="second", started_at=base + timedelta(hours=1)))

        assert [r.run_id for r in tracker.iter_runs()] == ["first", "second", "third"]

    def test_iteration_can_be_narrowed_to_one_model_family(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        tracker.record(run(run_id="gbm-run", model_family="lightgbm_match_winner"))
        tracker.record(run(run_id="bayes-run", model_family="bayesian_hierarchical_poisson"))

        selected = list(tracker.iter_runs(model_family="bayesian_hierarchical_poisson"))

        assert [r.run_id for r in selected] == ["bayes-run"]


class TestExperimentRun:
    def test_default_config_and_metrics_are_empty(self) -> None:
        minimal = ExperimentRun(
            run_id="run-x",
            model_family="elo_baseline",
            started_at=datetime(2026, 8, 6, 9, 0, tzinfo=UTC),
            finished_at=datetime(2026, 8, 6, 9, 1, tzinfo=UTC),
            status=ExperimentStatus.COMPLETED,
            dataset_version_id="gold-1",
            feature_set_version="v1",
        )

        assert minimal.config == {}
        assert minimal.metrics == {}
        assert minimal.random_seed is None

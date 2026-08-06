"""Tests for soccer_quant.experiment.postgres.

Same courtesy `tests/unit/data/storage/test_postgres.py` extends: connects
to the `postgres` service from `docker-compose.yml`, skipped (not failed) if
unreachable.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from soccer_quant.core.exceptions import ExperimentRunError, ImmutabilityError
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.experiment.postgres import PostgresExperimentTracker

_DSN = "postgresql://soccer_quant:soccer_quant_dev_only@localhost:5432/soccer_quant_dev"


def _postgres_reachable() -> bool:
    try:
        with psycopg.connect(_DSN, connect_timeout=2):
            return True
    except psycopg.OperationalError:
        return False


pytestmark = pytest.mark.integration

if not _postgres_reachable():
    pytest.skip(
        "postgres is not reachable at localhost:5432; run `docker compose up -d postgres`",
        allow_module_level=True,
    )


@pytest.fixture
def tracker() -> Iterator[PostgresExperimentTracker]:
    repo = PostgresExperimentTracker(_DSN)
    with psycopg.connect(_DSN) as conn:
        conn.execute("TRUNCATE TABLE experiment_runs")
        conn.commit()
    yield repo
    with psycopg.connect(_DSN) as conn:
        conn.execute("TRUNCATE TABLE experiment_runs")
        conn.commit()


def run(
    *,
    run_id: str = "run-1",
    model_family: str = "lightgbm_match_winner",
    started_at: datetime,
    num_leaves: int = 63,
    seed: int | None = 42,
    accuracy: float | None = 0.55,
    status: ExperimentStatus = ExperimentStatus.COMPLETED,
) -> ExperimentRun:
    return ExperimentRun(
        run_id=run_id,
        model_family=model_family,
        started_at=started_at,
        finished_at=started_at + timedelta(minutes=5),
        status=status,
        dataset_version_id="gold-2026-08-02",
        feature_set_version="v1",
        config={"num_leaves": num_leaves},
        random_seed=seed,
        metrics={"accuracy": accuracy} if accuracy is not None else {},
    )


class TestPostgresExperimentTracker:
    def test_recording_is_idempotent(
        self, tracker: PostgresExperimentTracker, ingested_at: datetime
    ) -> None:
        tracker.record(run(started_at=ingested_at))
        tracker.record(run(started_at=ingested_at))

        assert tracker.get("run-1") is not None

    def test_a_run_identifier_cannot_be_reused_for_different_contents(
        self, tracker: PostgresExperimentTracker, ingested_at: datetime
    ) -> None:
        tracker.record(run(started_at=ingested_at, num_leaves=63))

        with pytest.raises(ImmutabilityError, match="never be reused"):
            tracker.record(run(started_at=ingested_at, num_leaves=127))

    def test_an_absent_run_reads_as_none(self, tracker: PostgresExperimentTracker) -> None:
        assert tracker.get("does-not-exist") is None

    def test_requiring_an_absent_run_fails_loudly(self, tracker: PostgresExperimentTracker) -> None:
        with pytest.raises(ExperimentRunError, match="does-not-exist"):
            tracker.require("does-not-exist")

    def test_config_and_metrics_round_trip_through_jsonb(
        self, tracker: PostgresExperimentTracker, ingested_at: datetime
    ) -> None:
        tracker.record(run(started_at=ingested_at, num_leaves=127, accuracy=0.612))

        found = tracker.require("run-1")

        assert found.config == {"num_leaves": 127}
        assert found.metrics == {"accuracy": 0.612}

    def test_a_failed_run_may_be_recorded_with_no_metrics(
        self, tracker: PostgresExperimentTracker, ingested_at: datetime
    ) -> None:
        tracker.record(run(started_at=ingested_at, status=ExperimentStatus.FAILED, accuracy=None))

        found = tracker.require("run-1")

        assert found.status is ExperimentStatus.FAILED
        assert found.metrics == {}

    def test_a_null_seed_round_trips(
        self, tracker: PostgresExperimentTracker, ingested_at: datetime
    ) -> None:
        tracker.record(run(started_at=ingested_at, seed=None))

        assert tracker.require("run-1").random_seed is None

    def test_started_at_round_trips_as_utc(self, tracker: PostgresExperimentTracker) -> None:
        when = datetime(2026, 8, 6, 9, 0, tzinfo=UTC)
        tracker.record(run(started_at=when))

        assert tracker.require("run-1").started_at == when

    def test_iteration_is_ordered_oldest_first(
        self, tracker: PostgresExperimentTracker, ingested_at: datetime
    ) -> None:
        tracker.record(run(run_id="third", started_at=ingested_at + timedelta(hours=2)))
        tracker.record(run(run_id="first", started_at=ingested_at))
        tracker.record(run(run_id="second", started_at=ingested_at + timedelta(hours=1)))

        assert [r.run_id for r in tracker.iter_runs()] == ["first", "second", "third"]

    def test_iteration_can_be_narrowed_to_one_model_family(
        self, tracker: PostgresExperimentTracker, ingested_at: datetime
    ) -> None:
        tracker.record(
            run(run_id="gbm-run", started_at=ingested_at, model_family="lightgbm_match_winner")
        )
        tracker.record(
            run(
                run_id="bayes-run",
                started_at=ingested_at,
                model_family="bayesian_hierarchical_poisson",
            )
        )

        selected = list(tracker.iter_runs(model_family="bayesian_hierarchical_poisson"))

        assert [r.run_id for r in selected] == ["bayes-run"]

    def test_a_second_tracker_instance_sees_what_the_first_recorded(
        self, tracker: PostgresExperimentTracker, ingested_at: datetime
    ) -> None:
        tracker.record(run(started_at=ingested_at))

        reopened = PostgresExperimentTracker(_DSN)

        assert reopened.get("run-1") is not None

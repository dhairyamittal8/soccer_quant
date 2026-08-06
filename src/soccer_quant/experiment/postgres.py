"""PostgreSQL-backed experiment tracker.

ADR-0005 and `ExperimentTracker`'s own docstring (`ports.py`) are explicit
that experiment tracking lives in Postgres, not the Parquet lake: it is
small, relational, and the thing docs/ARCHITECTURE.md §8.8 requires stay
consistent -- a recorded run that could silently change its own config or
seed makes every reproducibility claim built on it worthless. Follows
`data.storage.postgres.PostgresDatasetVersionRepository`'s exact shape: one
short-lived connection per method, no held connection across calls.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from soccer_quant.core.exceptions import ExperimentRunError, ImmutabilityError
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus

_SCHEMA = """
CREATE TABLE IF NOT EXISTS experiment_runs (
    run_id TEXT PRIMARY KEY,
    model_family TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL,
    dataset_version_id TEXT NOT NULL,
    feature_set_version TEXT NOT NULL,
    config JSONB NOT NULL DEFAULT '{}',
    random_seed INTEGER,
    metrics JSONB NOT NULL DEFAULT '{}'
)
"""

_COLUMNS = (
    "run_id, model_family, started_at, finished_at, status, dataset_version_id, "
    "feature_set_version, config, random_seed, metrics"
)


class PostgresExperimentTracker:
    """`ExperimentTracker` over an `experiment_runs` table.

    Each method opens its own short-lived connection rather than holding one
    for the tracker's lifetime, matching the DuckDB/Parquet and other
    Postgres backends' statelessness and avoiding a connection that can go
    stale across a long training run.
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        with psycopg.connect(self._dsn) as conn:
            conn.execute(_SCHEMA)

    def _row_to_run(self, row: tuple[Any, ...]) -> ExperimentRun:
        (
            run_id,
            model_family,
            started_at,
            finished_at,
            status,
            dataset_version_id,
            feature_set_version,
            config,
            random_seed,
            metrics,
        ) = row
        return ExperimentRun(
            run_id=run_id,
            model_family=model_family,
            started_at=started_at.astimezone(UTC),
            finished_at=finished_at.astimezone(UTC),
            status=ExperimentStatus(status),
            dataset_version_id=dataset_version_id,
            feature_set_version=feature_set_version,
            config=config,
            random_seed=random_seed,
            metrics=metrics,
        )

    def record(self, run: ExperimentRun) -> None:
        with psycopg.connect(self._dsn) as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM experiment_runs WHERE run_id = %s",
                (run.run_id,),
            ).fetchone()
            if row is not None:
                existing = self._row_to_run(row)
                if existing != run:
                    raise ImmutabilityError(
                        f"experiment run {run.run_id!r} is already recorded with different "
                        "contents; a run identifier must never be reused"
                    )
                return
            conn.execute(
                f"INSERT INTO experiment_runs ({_COLUMNS}) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    run.run_id,
                    run.model_family,
                    run.started_at,
                    run.finished_at,
                    run.status.value,
                    run.dataset_version_id,
                    run.feature_set_version,
                    Jsonb(dict(run.config)),
                    run.random_seed,
                    Jsonb(dict(run.metrics)),
                ),
            )
            conn.commit()

    def get(self, run_id: str) -> ExperimentRun | None:
        with psycopg.connect(self._dsn) as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM experiment_runs WHERE run_id = %s",
                (run_id,),
            ).fetchone()
        return self._row_to_run(row) if row is not None else None

    def require(self, run_id: str) -> ExperimentRun:
        run = self.get(run_id)
        if run is None:
            raise ExperimentRunError(f"no experiment run recorded as {run_id!r}")
        return run

    def iter_runs(self, *, model_family: str | None = None) -> Iterator[ExperimentRun]:
        query = f"SELECT {_COLUMNS} FROM experiment_runs"
        params: tuple[Any, ...] = ()
        if model_family is not None:
            query += " WHERE model_family = %s"
            params = (model_family,)
        query += " ORDER BY started_at ASC"
        with psycopg.connect(self._dsn) as conn:
            rows = conn.execute(query, params).fetchall()
        for row in rows:
            yield self._row_to_run(row)

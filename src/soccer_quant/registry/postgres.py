"""PostgreSQL-backed model registry.

ADR-0005 and `ModelRegistry`'s own docstring (`ports.py`) are explicit that
the registry lives in Postgres, not alongside whatever artifact store
eventually holds a serialized model (ADR-0011 -- not built yet): it is
small, relational, and the thing that must stay consistent if anything
does -- a `model_version` that could point at different weights while
claiming to be unchanged breaks every downstream reproducibility claim.
Follows `data.storage.postgres.PostgresDatasetVersionRepository`'s exact
shape: one short-lived connection per method, no held connection across
calls.

Deliberately no `FOREIGN KEY` on `experiment_run_id` against
`experiment_runs`: the two tables are owned by separate, independently
constructible repository classes (`PostgresModelRegistry` and
`PostgresExperimentTracker`), and a real constraint would make this
class's schema initialization depend on the other class's table already
existing -- an ordering coupling no other pair of repositories in this
codebase has. `ModelRegistryEntry.experiment_run_id` is application-level
lineage, resolved through `ExperimentTracker.require()` by a caller that
wants it, the same as `ports.py`'s own docstring describes.
"""

from __future__ import annotations

from datetime import UTC
from typing import Any

import psycopg

from soccer_quant.core.exceptions import ImmutabilityError, ModelRegistryError
from soccer_quant.registry.ports import ModelRegistryEntry

_SCHEMA = """
CREATE TABLE IF NOT EXISTS model_registry_entries (
    model_version TEXT PRIMARY KEY,
    model_family TEXT NOT NULL,
    experiment_run_id TEXT NOT NULL,
    registered_at TIMESTAMPTZ NOT NULL,
    artifact_uri TEXT NOT NULL
)
"""

_COLUMNS = "model_version, model_family, experiment_run_id, registered_at, artifact_uri"


class PostgresModelRegistry:
    """`ModelRegistry` over a `model_registry_entries` table.

    Each method opens its own short-lived connection rather than holding one
    for the registry's lifetime, matching the other Postgres backends'
    statelessness.
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        with psycopg.connect(self._dsn) as conn:
            conn.execute(_SCHEMA)

    def _row_to_entry(self, row: tuple[Any, ...]) -> ModelRegistryEntry:
        model_version, model_family, experiment_run_id, registered_at, artifact_uri = row
        return ModelRegistryEntry(
            model_version=model_version,
            model_family=model_family,
            experiment_run_id=experiment_run_id,
            registered_at=registered_at.astimezone(UTC),
            artifact_uri=artifact_uri,
        )

    def register(self, entry: ModelRegistryEntry) -> None:
        with psycopg.connect(self._dsn) as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM model_registry_entries WHERE model_version = %s",
                (entry.model_version,),
            ).fetchone()
            if row is not None:
                existing = self._row_to_entry(row)
                if existing != entry:
                    raise ImmutabilityError(
                        f"model_version {entry.model_version!r} is already registered with "
                        "different contents; a model_version must never be reused"
                    )
                return
            conn.execute(
                f"INSERT INTO model_registry_entries ({_COLUMNS}) VALUES (%s, %s, %s, %s, %s)",
                (
                    entry.model_version,
                    entry.model_family,
                    entry.experiment_run_id,
                    entry.registered_at,
                    entry.artifact_uri,
                ),
            )
            conn.commit()

    def get(self, model_version: str) -> ModelRegistryEntry | None:
        with psycopg.connect(self._dsn) as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM model_registry_entries WHERE model_version = %s",
                (model_version,),
            ).fetchone()
        return self._row_to_entry(row) if row is not None else None

    def require(self, model_version: str) -> ModelRegistryEntry:
        entry = self.get(model_version)
        if entry is None:
            raise ModelRegistryError(f"no model registered as {model_version!r}")
        return entry

    def latest(self, model_family: str) -> ModelRegistryEntry | None:
        with psycopg.connect(self._dsn) as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM model_registry_entries WHERE model_family = %s "
                "ORDER BY registered_at DESC LIMIT 1",
                (model_family,),
            ).fetchone()
        return self._row_to_entry(row) if row is not None else None

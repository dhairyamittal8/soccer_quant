"""PostgreSQL-backed metadata store.

ADR-0005 and `storage.ports.DatasetVersionRepository`'s own docstring are
explicit that this one repository lives in Postgres, not alongside the
Parquet it describes: it is small, relational, and the thing that must stay
consistent if anything does — a dataset manifest that could disagree with
itself is exactly the failure `DatasetVersionRepository.register`'s
immutability check exists to prevent.
"""

from __future__ import annotations

from datetime import UTC
from typing import Any

import psycopg

from soccer_quant.core.exceptions import DatasetVersionError, ImmutabilityError
from soccer_quant.data.storage.ports import DatasetVersion

_SCHEMA = """
CREATE TABLE IF NOT EXISTS dataset_versions (
    version_id TEXT PRIMARY KEY,
    dataset_name TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    schema_version TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    source_content_hashes TEXT[] NOT NULL DEFAULT '{}'
)
"""


class PostgresDatasetVersionRepository:
    """`DatasetVersionRepository` over a `dataset_versions` table.

    Each method opens its own short-lived connection rather than holding one
    for the repository's lifetime, matching the DuckDB/Parquet backends'
    statelessness and avoiding a connection that can go stale across a long
    ingestion run.
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        with psycopg.connect(self._dsn) as conn:
            conn.execute(_SCHEMA)

    def _row_to_version(self, row: tuple[Any, ...]) -> DatasetVersion:
        version_id, dataset_name, created_at, schema_version, row_count, source_hashes = row
        return DatasetVersion(
            version_id=version_id,
            dataset_name=dataset_name,
            created_at=created_at.astimezone(UTC),
            schema_version=schema_version,
            row_count=row_count,
            source_content_hashes=tuple(source_hashes),
        )

    def register(self, version: DatasetVersion) -> None:
        with psycopg.connect(self._dsn) as conn:
            row = conn.execute(
                "SELECT version_id, dataset_name, created_at, schema_version, row_count, "
                "source_content_hashes FROM dataset_versions WHERE version_id = %s",
                (version.version_id,),
            ).fetchone()
            if row is not None:
                existing = self._row_to_version(row)
                if existing != version:
                    raise ImmutabilityError(
                        f"dataset version {version.version_id!r} is already registered "
                        "with different contents; a version identifier must never be reused"
                    )
                return
            conn.execute(
                "INSERT INTO dataset_versions "
                "(version_id, dataset_name, created_at, schema_version, row_count, "
                "source_content_hashes) VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    version.version_id,
                    version.dataset_name,
                    version.created_at,
                    version.schema_version,
                    version.row_count,
                    list(version.source_content_hashes),
                ),
            )
            conn.commit()

    def get(self, version_id: str) -> DatasetVersion | None:
        with psycopg.connect(self._dsn) as conn:
            row = conn.execute(
                "SELECT version_id, dataset_name, created_at, schema_version, row_count, "
                "source_content_hashes FROM dataset_versions WHERE version_id = %s",
                (version_id,),
            ).fetchone()
        return self._row_to_version(row) if row is not None else None

    def require(self, version_id: str) -> DatasetVersion:
        version = self.get(version_id)
        if version is None:
            raise DatasetVersionError(f"no dataset version registered as {version_id!r}")
        return version

    def latest(self, dataset_name: str) -> DatasetVersion | None:
        with psycopg.connect(self._dsn) as conn:
            row = conn.execute(
                "SELECT version_id, dataset_name, created_at, schema_version, row_count, "
                "source_content_hashes FROM dataset_versions WHERE dataset_name = %s "
                "ORDER BY created_at DESC LIMIT 1",
                (dataset_name,),
            ).fetchone()
        return self._row_to_version(row) if row is not None else None

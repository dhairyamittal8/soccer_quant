"""Tests for soccer_quant.data.storage.postgres.

ADR-0005 is explicit that the metadata store is proven against a real
Postgres, not an in-memory fake or SQLite — the whole point of putting
`DatasetVersionRepository` here rather than in DuckDB/Parquet is the ACID
guarantee, and only a real engine proves that. These tests connect to the
`postgres` service from `docker-compose.yml` (`docker compose up -d
postgres`) and are skipped, not failed, if it is unreachable — the same
courtesy `make check` extends to any environment without Docker.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from soccer_quant.core.exceptions import DatasetVersionError, ImmutabilityError
from soccer_quant.data.storage.ports import DatasetVersion
from soccer_quant.data.storage.postgres import PostgresDatasetVersionRepository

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
def versions() -> Iterator[PostgresDatasetVersionRepository]:
    repo = PostgresDatasetVersionRepository(_DSN)
    with psycopg.connect(_DSN) as conn:
        conn.execute("TRUNCATE TABLE dataset_versions")
        conn.commit()
    yield repo
    with psycopg.connect(_DSN) as conn:
        conn.execute("TRUNCATE TABLE dataset_versions")
        conn.commit()


def version(
    *, version_id: str = "gold-2026-08-02", created_at: datetime, rows: int = 380
) -> DatasetVersion:
    return DatasetVersion(
        version_id=version_id,
        dataset_name="fixtures",
        created_at=created_at,
        schema_version="1",
        row_count=rows,
        source_content_hashes=("a" * 64, "b" * 64),
    )


class TestPostgresDatasetVersionRepository:
    def test_registering_is_idempotent(
        self, versions: PostgresDatasetVersionRepository, ingested_at: datetime
    ) -> None:
        versions.register(version(created_at=ingested_at))
        versions.register(version(created_at=ingested_at))

        assert versions.get("gold-2026-08-02") is not None

    def test_a_version_identifier_cannot_be_reused_for_different_data(
        self, versions: PostgresDatasetVersionRepository, ingested_at: datetime
    ) -> None:
        versions.register(version(created_at=ingested_at, rows=380))

        with pytest.raises(ImmutabilityError, match="never be reused"):
            versions.register(version(created_at=ingested_at, rows=381))

    def test_an_absent_version_reads_as_none(
        self, versions: PostgresDatasetVersionRepository
    ) -> None:
        assert versions.get("does-not-exist") is None

    def test_requiring_an_absent_version_fails_loudly(
        self, versions: PostgresDatasetVersionRepository
    ) -> None:
        with pytest.raises(DatasetVersionError, match="does-not-exist"):
            versions.require("does-not-exist")

    def test_requiring_a_present_version_returns_it(
        self, versions: PostgresDatasetVersionRepository, ingested_at: datetime
    ) -> None:
        versions.register(version(created_at=ingested_at))

        found = versions.require("gold-2026-08-02")

        assert found.row_count == 380
        assert found.source_content_hashes == ("a" * 64, "b" * 64)

    def test_latest_returns_the_most_recent_snapshot(
        self, versions: PostgresDatasetVersionRepository, ingested_at: datetime
    ) -> None:
        versions.register(version(version_id="older", created_at=ingested_at))
        versions.register(version(version_id="newer", created_at=ingested_at + timedelta(days=1)))

        latest = versions.latest("fixtures")

        assert latest is not None
        assert latest.version_id == "newer"

    def test_latest_is_scoped_to_one_dataset(
        self, versions: PostgresDatasetVersionRepository, ingested_at: datetime
    ) -> None:
        versions.register(version(version_id="fixtures-v1", created_at=ingested_at))

        assert versions.latest("odds") is None

    def test_created_at_round_trips_as_utc(
        self, versions: PostgresDatasetVersionRepository
    ) -> None:
        when = datetime(2026, 8, 2, 12, 30, tzinfo=UTC)
        versions.register(version(created_at=when))

        found = versions.require("gold-2026-08-02")

        assert found.created_at == when

    def test_a_second_repository_instance_sees_what_the_first_registered(
        self, versions: PostgresDatasetVersionRepository, ingested_at: datetime
    ) -> None:
        versions.register(version(created_at=ingested_at))

        reopened = PostgresDatasetVersionRepository(_DSN)

        assert reopened.get("gold-2026-08-02") is not None

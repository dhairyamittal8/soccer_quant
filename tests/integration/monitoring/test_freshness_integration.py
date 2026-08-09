"""Integration test for soccer_quant.monitoring.freshness against a real
`PostgresDatasetVersionRepository` (Milestone 15 commit 2).

`monitoring.freshness` is pure over the `DatasetVersionRepository`
Protocol and already unit-tested against an in-memory fake
(`tests/unit/monitoring/test_freshness.py`). What that suite cannot prove
is that a *real* `DatasetVersion.created_at` -- round-tripped through
Postgres, including its own timezone handling
(`PostgresDatasetVersionRepository._row_to_version`'s `.astimezone(UTC)`)
-- still produces the age this module expects. ADR-0005's own standing
rule is that the metadata store is proven against a real Postgres, not a
fake; this is that proof for `monitoring.freshness`, mirroring
`tests/unit/data/storage/test_postgres.py`'s own skip-if-unreachable
pattern exactly.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from soccer_quant.data.storage.ports import DatasetVersion
from soccer_quant.data.storage.postgres import PostgresDatasetVersionRepository
from soccer_quant.monitoring.freshness import check_all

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


class TestFreshnessAgainstRealPostgres:
    def test_a_recently_registered_snapshot_is_fresh(
        self, versions: PostgresDatasetVersionRepository
    ) -> None:
        now = datetime.now(UTC)
        versions.register(
            DatasetVersion(
                version_id="gold-2026-08-09",
                dataset_name="market_odds",
                created_at=now - timedelta(hours=1),
                schema_version="1",
                row_count=1000,
                source_content_hashes=("a" * 64,),
            )
        )

        (report,) = check_all(
            versions, max_age_by_dataset={"market_odds": timedelta(hours=24)}, as_of=now
        )

        assert report.latest_version_id == "gold-2026-08-09"
        assert report.is_stale is False
        assert report.age is not None
        assert report.age > timedelta(0)

    def test_a_dataset_never_registered_in_postgres_is_maximally_stale(
        self, versions: PostgresDatasetVersionRepository
    ) -> None:
        now = datetime.now(UTC)

        (report,) = check_all(
            versions, max_age_by_dataset={"never_published": timedelta(hours=24)}, as_of=now
        )

        assert report.latest_version_id is None
        assert report.is_stale is True

    def test_an_old_snapshot_is_reported_stale(
        self, versions: PostgresDatasetVersionRepository
    ) -> None:
        now = datetime.now(UTC)
        versions.register(
            DatasetVersion(
                version_id="gold-old",
                dataset_name="market_odds",
                created_at=now - timedelta(days=7),
                schema_version="1",
                row_count=1000,
                source_content_hashes=("b" * 64,),
            )
        )

        (report,) = check_all(
            versions, max_age_by_dataset={"market_odds": timedelta(hours=24)}, as_of=now
        )

        assert report.is_stale is True

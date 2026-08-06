"""Tests for soccer_quant.registry.postgres.

Same courtesy `tests/unit/data/storage/test_postgres.py` extends: connects
to the `postgres` service from `docker-compose.yml`, skipped (not failed) if
unreachable.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from soccer_quant.core.exceptions import ImmutabilityError, ModelRegistryError
from soccer_quant.registry.ports import ModelRegistryEntry
from soccer_quant.registry.postgres import PostgresModelRegistry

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
def registry() -> Iterator[PostgresModelRegistry]:
    repo = PostgresModelRegistry(_DSN)
    with psycopg.connect(_DSN) as conn:
        conn.execute("TRUNCATE TABLE model_registry_entries")
        conn.commit()
    yield repo
    with psycopg.connect(_DSN) as conn:
        conn.execute("TRUNCATE TABLE model_registry_entries")
        conn.commit()


def entry(
    *,
    model_version: str = "lightgbm_match_winner-v1",
    model_family: str = "lightgbm_match_winner",
    experiment_run_id: str = "run-1",
    registered_at: datetime,
    artifact_uri: str = "file:///models/lightgbm_match_winner-v1.pkl",
) -> ModelRegistryEntry:
    return ModelRegistryEntry(
        model_version=model_version,
        model_family=model_family,
        experiment_run_id=experiment_run_id,
        registered_at=registered_at,
        artifact_uri=artifact_uri,
    )


class TestPostgresModelRegistry:
    def test_registering_is_idempotent(
        self, registry: PostgresModelRegistry, ingested_at: datetime
    ) -> None:
        registry.register(entry(registered_at=ingested_at))
        registry.register(entry(registered_at=ingested_at))

        assert registry.get("lightgbm_match_winner-v1") is not None

    def test_a_model_version_cannot_be_reused_for_different_contents(
        self, registry: PostgresModelRegistry, ingested_at: datetime
    ) -> None:
        registry.register(entry(registered_at=ingested_at, artifact_uri="file:///models/a.pkl"))

        with pytest.raises(ImmutabilityError, match="never be reused"):
            registry.register(entry(registered_at=ingested_at, artifact_uri="file:///models/b.pkl"))

    def test_an_absent_model_reads_as_none(self, registry: PostgresModelRegistry) -> None:
        assert registry.get("does-not-exist") is None

    def test_requiring_an_absent_model_fails_loudly(self, registry: PostgresModelRegistry) -> None:
        with pytest.raises(ModelRegistryError, match="does-not-exist"):
            registry.require("does-not-exist")

    def test_requiring_a_present_model_returns_it(
        self, registry: PostgresModelRegistry, ingested_at: datetime
    ) -> None:
        registry.register(entry(registered_at=ingested_at, experiment_run_id="run-42"))

        found = registry.require("lightgbm_match_winner-v1")

        assert found.experiment_run_id == "run-42"

    def test_registered_at_round_trips_as_utc(self, registry: PostgresModelRegistry) -> None:
        when = datetime(2026, 8, 6, 9, 0, tzinfo=UTC)
        registry.register(entry(registered_at=when))

        assert registry.require("lightgbm_match_winner-v1").registered_at == when

    def test_latest_returns_the_most_recently_registered_entry(
        self, registry: PostgresModelRegistry, ingested_at: datetime
    ) -> None:
        registry.register(entry(model_version="v1", registered_at=ingested_at))
        registry.register(entry(model_version="v2", registered_at=ingested_at + timedelta(days=1)))

        latest = registry.latest("lightgbm_match_winner")

        assert latest is not None
        assert latest.model_version == "v2"

    def test_latest_is_scoped_to_one_model_family(
        self, registry: PostgresModelRegistry, ingested_at: datetime
    ) -> None:
        registry.register(
            entry(
                model_version="v1",
                model_family="lightgbm_match_winner",
                registered_at=ingested_at,
            )
        )

        assert registry.latest("bayesian_hierarchical_poisson") is None

    def test_a_second_registry_instance_sees_what_the_first_registered(
        self, registry: PostgresModelRegistry, ingested_at: datetime
    ) -> None:
        registry.register(entry(registered_at=ingested_at))

        reopened = PostgresModelRegistry(_DSN)

        assert reopened.get("lightgbm_match_winner-v1") is not None

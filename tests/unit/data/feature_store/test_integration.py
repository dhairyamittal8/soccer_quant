"""End-to-end integration test for the feature store built in M4.

Wires every piece from commits 1-4 together against the *real* DuckDB+
Parquet backends (not the in-memory fakes each commit's own unit tests
use): Bronze and Silver from `storage/duckdb_parquet.py` (M3), a
`PointInTimeView`-driven transform, the Gold `DuckDbParquetFeatureStore`,
`FeatureDefinitionRepository`, and `publish_snapshot`/`collect_lineage`.

The property under test end-to-end is the one every prior commit's unit
tests only checked in isolation: a fact ingested *after* a build's `as_of`
must not reach that build's Gold snapshot, all the way from a Silver write
through to a `get_features` read. No live external service is involved
(DuckDB/Parquet run in-process against `tmp_path`), so this does not carry
the `integration` marker reserved for tests requiring one (e.g. Postgres).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

from soccer_quant.core.exceptions import ImmutabilityError
from soccer_quant.core.identifiers import (
    CanonicalId,
    EntityType,
    NaturalKeyPart,
    derive_canonical_id,
)
from soccer_quant.data.feature_store.duckdb_parquet import DuckDbParquetFeatureStore
from soccer_quant.data.feature_store.ports import FeatureFrame, FeatureRow, PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition, validate_frame_columns
from soccer_quant.data.feature_store.snapshot import collect_lineage, publish_snapshot
from soccer_quant.data.providers.ports import DatasetType, RawBatch
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.storage.duckdb_parquet import (
    DuckDbParquetBronzeRepository,
    DuckDbParquetRecordRepository,
)
from soccer_quant.data.storage.ports import DatasetVersion

PROVIDER_ID = "fake_provider"
T0 = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)  # when Arsenal/Chelsea ratings were ingested
T1 = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)  # the Gold build's as_of
T2 = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)  # when Liverpool's rating was ingested — after T1


class Rating(CanonicalRecord):
    """A minimal record type, standing in for a real domain schema —
    consistent with every other test file in this suite that exercises
    generic storage/feature-store machinery rather than football semantics.
    """

    entity_type: ClassVar[EntityType] = EntityType.TEAM_RATING

    team: str
    value: float

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.team,)


class InMemoryDatasetVersionRepository:
    """As in test_snapshot.py: publish_snapshot only depends on the
    Protocol, and this environment has no live Postgres to exercise
    PostgresDatasetVersionRepository against."""

    def __init__(self) -> None:
        self._versions: dict[str, DatasetVersion] = {}

    def register(self, version: DatasetVersion) -> None:
        existing = self._versions.get(version.version_id)
        if existing is not None:
            if existing != version:
                raise ImmutabilityError(f"{version.version_id} already registered differently")
            return
        self._versions[version.version_id] = version

    def get(self, version_id: str) -> DatasetVersion | None:
        return self._versions.get(version_id)

    def require(self, version_id: str) -> DatasetVersion:
        version = self.get(version_id)
        assert version is not None
        return version

    def latest(self, dataset_name: str) -> DatasetVersion | None:
        matching = [v for v in self._versions.values() if v.dataset_name == dataset_name]
        return max(matching, key=lambda v: v.created_at) if matching else None


def _rating(team: str, value: float, ingested_at: datetime) -> Rating:
    return Rating(
        team=team,
        value=value,
        ingested_at=ingested_at,
        sources=(
            SourceRef(provider_id=PROVIDER_ID, provider_native_id=team, retrieved_at=ingested_at),
        ),
    )


def _double_value(view: PointInTimeView[Rating], entity_id: CanonicalId) -> dict[str, float] | None:
    """The test's stand-in feature transform: doubles a rating's value.

    Deliberately trivial — real feature transforms (recent form, rest days,
    home/away splits) are out of this milestone's scope; what this proves
    is that a transform reading only through `PointInTimeView` composes
    correctly with everything downstream of it.
    """
    rating = view.get(entity_id)
    if rating is None:
        return None
    return {"value_x2": rating.value * 2.0}


def _build_and_publish(
    tmp_path: Path,
    records: DuckDbParquetRecordRepository[Rating],
    bronze: DuckDbParquetBronzeRepository,
    versions: InMemoryDatasetVersionRepository,
    entity_ids: list[CanonicalId],
    as_of: datetime,
) -> tuple[FeatureFrame, DatasetVersion]:
    definition = FeatureDefinition(
        name="rating_x2",
        version="v1",
        description="Twice the stored rating value.",
        entity_type=EntityType.TEAM_RATING,
        feature_names=("value_x2",),
        source_entity_types=(EntityType.TEAM_RATING,),
        transformation_version="1",
        created_at=as_of,
    )

    view = PointInTimeView(records, as_of)
    rows = []
    for entity_id in entity_ids:
        values = _double_value(view, entity_id)
        if values is None:
            continue
        validate_frame_columns(definition, values.keys())
        rows.append(FeatureRow(entity_id=entity_id, values=values))
    frame = FeatureFrame(
        feature_set=definition.name,
        feature_set_version=definition.version,
        as_of=as_of,
        rows=tuple(rows),
    )

    store = DuckDbParquetFeatureStore(tmp_path / "gold", definition.name, definition.version)
    store.write_frame(frame)

    lineage = collect_lineage(
        bronze, provider_ids=[PROVIDER_ID], datasets=[DatasetType.TEAM_RATING]
    )
    version = publish_snapshot(
        versions,
        dataset_name=definition.name,
        version_id=f"{definition.name}-{as_of.isoformat()}",
        schema_version=definition.version,
        row_count=len(frame.rows),
        source_content_hashes=lineage,
        created_at=as_of,
    )
    return frame, version


class TestFeatureStoreEndToEnd:
    def test_a_fact_ingested_after_as_of_does_not_reach_gold(self, tmp_path: Path) -> None:
        bronze = DuckDbParquetBronzeRepository(tmp_path / "bronze")
        records: DuckDbParquetRecordRepository[Rating] = DuckDbParquetRecordRepository(
            tmp_path / "silver", Rating
        )
        bronze.add(
            RawBatch(
                provider_id=PROVIDER_ID,
                dataset=DatasetType.TEAM_RATING,
                fetched_at=T0,
                payload=b"arsenal,chelsea ratings",
            )
        )
        records.add_all([_rating("Arsenal", 900.0, T0), _rating("Chelsea", 1000.0, T0)])
        # Ingested *after* T1, the build's as_of — must not leak into it.
        records.add_all([_rating("Liverpool", 950.0, T2)])

        arsenal_id = derive_canonical_id(EntityType.TEAM_RATING, "Arsenal")
        chelsea_id = derive_canonical_id(EntityType.TEAM_RATING, "Chelsea")
        liverpool_id = derive_canonical_id(EntityType.TEAM_RATING, "Liverpool")
        versions = InMemoryDatasetVersionRepository()

        frame, version = _build_and_publish(
            tmp_path,
            records,
            bronze,
            versions,
            [arsenal_id, chelsea_id, liverpool_id],
            T1,
        )

        assert {row.entity_id for row in frame.rows} == {arsenal_id, chelsea_id}
        assert version.row_count == 2
        assert len(version.source_content_hashes) == 1

        store = DuckDbParquetFeatureStore(tmp_path / "gold", "rating_x2", "v1")
        served = store.get_features([arsenal_id, chelsea_id, liverpool_id], T1)

        served_ids = {row.entity_id for row in served.rows}
        assert served_ids == {arsenal_id, chelsea_id}
        assert liverpool_id not in served_ids
        arsenal_row = served.get(arsenal_id)
        assert arsenal_row is not None
        assert arsenal_row.values == {"value_x2": 1800.0}

    def test_a_read_as_of_after_the_late_fact_sees_it(self, tmp_path: Path) -> None:
        bronze = DuckDbParquetBronzeRepository(tmp_path / "bronze")
        records: DuckDbParquetRecordRepository[Rating] = DuckDbParquetRecordRepository(
            tmp_path / "silver", Rating
        )
        records.add_all([_rating("Liverpool", 950.0, T2)])
        liverpool_id = derive_canonical_id(EntityType.TEAM_RATING, "Liverpool")
        versions = InMemoryDatasetVersionRepository()

        frame, _version = _build_and_publish(
            tmp_path, records, bronze, versions, [liverpool_id], T2
        )

        assert {row.entity_id for row in frame.rows} == {liverpool_id}

    def test_rebuilding_over_unchanged_silver_does_not_mint_a_new_version(
        self, tmp_path: Path
    ) -> None:
        bronze = DuckDbParquetBronzeRepository(tmp_path / "bronze")
        records: DuckDbParquetRecordRepository[Rating] = DuckDbParquetRecordRepository(
            tmp_path / "silver", Rating
        )
        records.add_all([_rating("Arsenal", 900.0, T0)])
        arsenal_id = derive_canonical_id(EntityType.TEAM_RATING, "Arsenal")
        versions = InMemoryDatasetVersionRepository()

        _frame1, version1 = _build_and_publish(
            tmp_path, records, bronze, versions, [arsenal_id], T1
        )
        _frame2, version2 = _build_and_publish(
            tmp_path, records, bronze, versions, [arsenal_id], T1
        )

        assert version1.version_id == version2.version_id

"""Tests for soccer_quant.data.feature_store.snapshot.

Two behaviours are under test. `collect_lineage` must reduce Bronze's
stored batches to a stable, deduplicated set of content hashes regardless
of which (provider, dataset) pairs are asked for. `publish_snapshot` must
be idempotent the same way the rest of this system's writes are: rebuilding
Gold from unchanged Silver must not mint a new dataset version.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

from soccer_quant.core.exceptions import ImmutabilityError
from soccer_quant.data.feature_store.snapshot import collect_lineage, publish_snapshot
from soccer_quant.data.providers.ports import DatasetType, RawBatch
from soccer_quant.data.storage.ports import DatasetVersion

CREATED_AT = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)


class InMemoryBronzeRepository:
    def __init__(self, batches: list[RawBatch]) -> None:
        self._batches = batches

    def add(self, batch: RawBatch) -> bool:
        raise NotImplementedError("not exercised by these tests")

    def contains(self, provider_id: str, dataset: DatasetType, content_hash: str) -> bool:
        raise NotImplementedError("not exercised by these tests")

    def iter_batches(
        self,
        *,
        provider_id: str | None = None,
        dataset: DatasetType | None = None,
        fetched_from: datetime | None = None,
        fetched_until: datetime | None = None,
    ) -> Iterator[RawBatch]:
        yield from (
            b
            for b in self._batches
            if (provider_id is None or b.provider_id == provider_id)
            and (dataset is None or b.dataset == dataset)
        )


class InMemoryDatasetVersionRepository:
    def __init__(self) -> None:
        self._versions: dict[str, DatasetVersion] = {}

    def register(self, version: DatasetVersion) -> None:
        existing = self._versions.get(version.version_id)
        if existing is not None:
            if existing != version:
                raise ImmutabilityError(
                    f"dataset version {version.version_id!r} is already registered "
                    "with different contents"
                )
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
        if not matching:
            return None
        return max(matching, key=lambda v: v.created_at)


def _batch(*, provider_id: str = "p1", dataset: DatasetType, payload: bytes) -> RawBatch:
    return RawBatch(
        provider_id=provider_id,
        dataset=dataset,
        fetched_at=CREATED_AT,
        payload=payload,
    )


class TestCollectLineage:
    def test_returns_content_hashes_for_matching_batches(self) -> None:
        one = _batch(dataset=DatasetType.MATCH_RESULTS, payload=b"a")
        two = _batch(dataset=DatasetType.MATCH_RESULTS, payload=b"b")
        bronze = InMemoryBronzeRepository([one, two])

        hashes = collect_lineage(bronze, provider_ids=["p1"], datasets=[DatasetType.MATCH_RESULTS])

        assert set(hashes) == {one.content_hash, two.content_hash}

    def test_excludes_batches_outside_the_requested_provider_or_dataset(self) -> None:
        wanted = _batch(dataset=DatasetType.MATCH_RESULTS, payload=b"a")
        other_provider = _batch(provider_id="p2", dataset=DatasetType.MATCH_RESULTS, payload=b"b")
        other_dataset = _batch(dataset=DatasetType.MATCH_ODDS_HISTORICAL, payload=b"c")
        bronze = InMemoryBronzeRepository([wanted, other_provider, other_dataset])

        hashes = collect_lineage(bronze, provider_ids=["p1"], datasets=[DatasetType.MATCH_RESULTS])

        assert hashes == (wanted.content_hash,)

    def test_is_deduplicated_and_deterministically_ordered(self) -> None:
        batch = _batch(dataset=DatasetType.MATCH_RESULTS, payload=b"a")
        bronze = InMemoryBronzeRepository([batch])

        first = collect_lineage(bronze, provider_ids=["p1"], datasets=[DatasetType.MATCH_RESULTS])
        second = collect_lineage(bronze, provider_ids=["p1"], datasets=[DatasetType.MATCH_RESULTS])

        assert first == second == (batch.content_hash,)

    def test_no_matching_batches_yields_an_empty_tuple(self) -> None:
        bronze = InMemoryBronzeRepository([])

        hashes = collect_lineage(bronze, provider_ids=["p1"], datasets=[DatasetType.MATCH_RESULTS])

        assert hashes == ()


class TestPublishSnapshot:
    def test_the_first_publish_registers_a_new_version(self) -> None:
        versions = InMemoryDatasetVersionRepository()

        published = publish_snapshot(
            versions,
            dataset_name="features_v1",
            version_id="v1",
            schema_version="1",
            row_count=10,
            source_content_hashes=("h1", "h2"),
            created_at=CREATED_AT,
        )

        assert published.version_id == "v1"
        assert versions.require("v1") == published

    def test_republishing_unchanged_content_does_not_mint_a_new_version(self) -> None:
        versions = InMemoryDatasetVersionRepository()
        first = publish_snapshot(
            versions,
            dataset_name="features_v1",
            version_id="v1",
            schema_version="1",
            row_count=10,
            source_content_hashes=("h1", "h2"),
            created_at=CREATED_AT,
        )

        second = publish_snapshot(
            versions,
            dataset_name="features_v1",
            version_id="v2",
            schema_version="1",
            row_count=10,
            source_content_hashes=("h2", "h1"),  # same set, different order
            created_at=CREATED_AT,
        )

        assert second == first
        assert versions.get("v2") is None

    def test_changed_row_count_registers_a_new_version(self) -> None:
        versions = InMemoryDatasetVersionRepository()
        publish_snapshot(
            versions,
            dataset_name="features_v1",
            version_id="v1",
            schema_version="1",
            row_count=10,
            source_content_hashes=("h1",),
            created_at=CREATED_AT,
        )

        second = publish_snapshot(
            versions,
            dataset_name="features_v1",
            version_id="v2",
            schema_version="1",
            row_count=11,
            source_content_hashes=("h1",),
            created_at=CREATED_AT,
        )

        assert second.version_id == "v2"
        assert versions.require("v2").row_count == 11

    def test_changed_lineage_registers_a_new_version(self) -> None:
        versions = InMemoryDatasetVersionRepository()
        publish_snapshot(
            versions,
            dataset_name="features_v1",
            version_id="v1",
            schema_version="1",
            row_count=10,
            source_content_hashes=("h1",),
            created_at=CREATED_AT,
        )

        second = publish_snapshot(
            versions,
            dataset_name="features_v1",
            version_id="v2",
            schema_version="1",
            row_count=10,
            source_content_hashes=("h1", "h2"),
            created_at=CREATED_AT,
        )

        assert second.version_id == "v2"

    def test_different_dataset_names_do_not_interfere(self) -> None:
        versions = InMemoryDatasetVersionRepository()
        publish_snapshot(
            versions,
            dataset_name="features_v1",
            version_id="v1",
            schema_version="1",
            row_count=10,
            source_content_hashes=("h1",),
            created_at=CREATED_AT,
        )

        other = publish_snapshot(
            versions,
            dataset_name="features_v2_other",
            version_id="w1",
            schema_version="1",
            row_count=10,
            source_content_hashes=("h1",),
            created_at=CREATED_AT,
        )

        assert other.version_id == "w1"
        assert versions.require("v1").version_id == "v1"

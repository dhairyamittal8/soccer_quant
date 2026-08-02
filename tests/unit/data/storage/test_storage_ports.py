"""Tests for soccer_quant.data.storage.ports.

The interfaces have no behaviour of their own, so what is under test is the
*contract*: the in-memory implementations below are written to it exactly,
and these tests pin the parts a real DuckDB or Postgres backend will
have to reproduce. Three properties matter most, and each corresponds to a
silent failure if a backend gets it wrong — a lost correction, a
double-counted entity, or a backtest reading data it never saw.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from typing import ClassVar

import pytest

from soccer_quant.core.exceptions import (
    DatasetVersionError,
    ImmutabilityError,
    RecordNotFoundError,
)
from soccer_quant.core.identifiers import (
    CanonicalId,
    EntityType,
    NaturalKeyPart,
    derive_canonical_id,
)
from soccer_quant.data.providers.ports import DatasetType, RawBatch
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.storage.ports import (
    BronzeRepository,
    DatasetVersion,
    DatasetVersionRepository,
    RecordRepository,
)

# ---------------------------------------------------------------------------
# In-memory implementations of the ports under test.
#
# They live here rather than in `src/` deliberately: Milestone 2's scope is
# repository *interfaces*, and shipping an in-memory backend would be
# production code with no production caller. The first real backend (ADR-0005)
# should be designed against real data, not against whatever shape a test
# double happened to take.
#
# They are written to the contract exactly — idempotent writes, conflict
# detection, inclusive point-in-time cutoffs — because a fake more permissive
# than the interface it stands for lets tests pass against behaviour no real
# backend provides.
# ---------------------------------------------------------------------------


class InMemoryBronzeRepository:
    """Append-only raw payload store, keyed by content."""

    def __init__(self) -> None:
        self._batches: dict[tuple[str, DatasetType, str], RawBatch] = {}

    def add(self, batch: RawBatch) -> bool:
        key = (batch.provider_id, batch.dataset, batch.content_hash)
        if key in self._batches:
            return False
        self._batches[key] = batch
        return True

    def contains(self, provider_id: str, dataset: DatasetType, content_hash: str) -> bool:
        return (provider_id, dataset, content_hash) in self._batches

    def iter_batches(
        self,
        *,
        provider_id: str | None = None,
        dataset: DatasetType | None = None,
        fetched_from: datetime | None = None,
        fetched_until: datetime | None = None,
    ) -> Iterator[RawBatch]:
        selected = [
            stored
            for stored in self._batches.values()
            if (provider_id is None or stored.provider_id == provider_id)
            and (dataset is None or stored.dataset == dataset)
            and (fetched_from is None or stored.fetched_at >= fetched_from)
            and (fetched_until is None or stored.fetched_at <= fetched_until)
        ]
        # Oldest first: replay must reproduce the order facts arrived in, or a
        # correction could be applied before the record it corrects.
        yield from sorted(selected, key=lambda stored: stored.fetched_at)


class InMemoryRecordRepository[RecordT: CanonicalRecord]:
    """Canonical record store with bitemporal reads."""

    def __init__(self) -> None:
        self._records: dict[tuple[CanonicalId, int], RecordT] = {}

    def add_all(self, records: Iterable[RecordT]) -> int:
        written = 0
        for record in records:
            key = (record.canonical_id, record.record_version)
            existing = self._records.get(key)
            if existing is not None:
                if not existing.content_equals(record):
                    raise ImmutabilityError(
                        f"{record.canonical_id} v{record.record_version} is already "
                        "stored with different contents; a correction must be a new "
                        "record_version"
                    )
                continue
            self._records[key] = record
            written += 1
        return written

    @staticmethod
    def _newest(versions: list[RecordT]) -> RecordT:
        return max(versions, key=lambda record: (record.record_version, record.ingested_at))

    def get(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT | None:
        versions = [
            record
            for (record_id, _), record in self._records.items()
            if record_id == canonical_id and (known_at is None or record.ingested_at <= known_at)
        ]
        return self._newest(versions) if versions else None

    def require(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT:
        record = self.get(canonical_id, known_at=known_at)
        if record is None:
            raise RecordNotFoundError(f"no record known for {canonical_id!r} as of {known_at!r}")
        return record

    def iter_records(self, *, known_at: datetime | None = None) -> Iterator[RecordT]:
        by_id: dict[CanonicalId, list[RecordT]] = {}
        for record in self._records.values():
            if known_at is not None and record.ingested_at > known_at:
                continue
            by_id.setdefault(record.canonical_id, []).append(record)
        for versions in by_id.values():
            yield self._newest(versions)


class InMemoryDatasetVersionRepository:
    """Registry of published Gold snapshots."""

    def __init__(self) -> None:
        self._versions: dict[str, DatasetVersion] = {}

    def register(self, version: DatasetVersion) -> None:
        existing = self._versions.get(version.version_id)
        if existing is not None and existing != version:
            raise ImmutabilityError(
                f"dataset version {version.version_id!r} is already registered with "
                "different contents; a version identifier must never be reused"
            )
        self._versions[version.version_id] = version

    def get(self, version_id: str) -> DatasetVersion | None:
        return self._versions.get(version_id)

    def require(self, version_id: str) -> DatasetVersion:
        version = self._versions.get(version_id)
        if version is None:
            raise DatasetVersionError(f"no dataset version registered as {version_id!r}")
        return version

    def latest(self, dataset_name: str) -> DatasetVersion | None:
        candidates = [
            version for version in self._versions.values() if version.dataset_name == dataset_name
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda version: version.created_at)


@pytest.fixture
def bronze() -> InMemoryBronzeRepository:
    return InMemoryBronzeRepository()


@pytest.fixture
def versions() -> InMemoryDatasetVersionRepository:
    return InMemoryDatasetVersionRepository()


class Rating(CanonicalRecord):
    """A minimal record type, so the repository contract can be tested."""

    entity_type: ClassVar[EntityType] = EntityType.TEAM_RATING

    team: str
    value: float

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.team,)


def rating(
    source: SourceRef,
    ingested_at: datetime,
    *,
    team: str = "Arsenal",
    value: float = 1800.0,
    version: int = 1,
) -> Rating:
    return Rating(
        team=team,
        value=value,
        record_version=version,
        ingested_at=ingested_at,
        sources=(source,),
    )


def batch(
    *,
    payload: bytes = b"payload",
    provider_id: str = "football_data_co_uk",
    dataset: DatasetType = DatasetType.FIXTURES,
    fetched_at: datetime | None = None,
) -> RawBatch:
    return RawBatch(
        provider_id=provider_id,
        dataset=dataset,
        fetched_at=fetched_at or datetime(2026, 8, 2, 12, 0, tzinfo=UTC),
        payload=payload,
    )


class TestPortsAreSatisfiable:
    def test_the_in_memory_implementations_satisfy_their_ports(
        self,
        bronze: InMemoryBronzeRepository,
        versions: InMemoryDatasetVersionRepository,
    ) -> None:
        bronze_port: BronzeRepository = bronze
        version_port: DatasetVersionRepository = versions
        record_port: RecordRepository[Rating] = InMemoryRecordRepository[Rating]()

        assert isinstance(bronze_port, BronzeRepository)
        assert isinstance(version_port, DatasetVersionRepository)
        assert isinstance(record_port, RecordRepository)

    def test_bronze_exposes_no_way_to_mutate_stored_data(self) -> None:
        # Immutability by omission, not by convention. A Bronze payload that
        # can be edited makes every historical claim unverifiable, so the
        # interface offers callers no way to try.
        assert not hasattr(BronzeRepository, "update")
        assert not hasattr(BronzeRepository, "delete")
        assert not hasattr(BronzeRepository, "remove")


class TestBronzeRepository:
    def test_a_new_payload_is_stored(self, bronze: InMemoryBronzeRepository) -> None:
        assert bronze.add(batch(payload=b"first")) is True

    def test_an_identical_payload_is_reported_as_already_held(
        self, bronze: InMemoryBronzeRepository
    ) -> None:
        # FULL_SNAPSHOT providers republish a whole season every fetch, so
        # most fetches return bytes already stored. The boolean lets ingestion
        # skip the parse and the downstream write without comparing payloads
        # itself.
        bronze.add(batch(payload=b"same"))

        assert bronze.add(batch(payload=b"same")) is False

    def test_changed_content_is_stored_alongside_the_original(
        self, bronze: InMemoryBronzeRepository
    ) -> None:
        bronze.add(batch(payload=b"first"))
        bronze.add(batch(payload=b"revised"))

        assert len(list(bronze.iter_batches())) == 2

    def test_the_same_bytes_from_different_providers_are_distinct(
        self, bronze: InMemoryBronzeRepository
    ) -> None:
        bronze.add(batch(payload=b"same", provider_id="a"))

        assert bronze.add(batch(payload=b"same", provider_id="b")) is True

    def test_replay_is_ordered_oldest_first(self, bronze: InMemoryBronzeRepository) -> None:
        # Rebuilding Silver in an arbitrary order would let a correction be
        # applied before the record it corrects, producing a state that never
        # actually existed.
        base = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
        bronze.add(batch(payload=b"third", fetched_at=base + timedelta(days=2)))
        bronze.add(batch(payload=b"first", fetched_at=base))
        bronze.add(batch(payload=b"second", fetched_at=base + timedelta(days=1)))

        assert [b.payload for b in bronze.iter_batches()] == [b"first", b"second", b"third"]

    def test_replay_can_be_narrowed_by_provider_and_dataset(
        self, bronze: InMemoryBronzeRepository
    ) -> None:
        bronze.add(batch(payload=b"a", provider_id="one", dataset=DatasetType.FIXTURES))
        bronze.add(batch(payload=b"b", provider_id="two", dataset=DatasetType.FIXTURES))
        bronze.add(batch(payload=b"c", provider_id="one", dataset=DatasetType.WEATHER))

        selected = list(bronze.iter_batches(provider_id="one", dataset=DatasetType.FIXTURES))

        assert [b.payload for b in selected] == [b"a"]

    def test_containment_is_checkable_without_fetching(
        self, bronze: InMemoryBronzeRepository
    ) -> None:
        stored = batch(payload=b"held")
        bronze.add(stored)

        assert bronze.contains(stored.provider_id, stored.dataset, stored.content_hash)
        assert not bronze.contains(stored.provider_id, stored.dataset, "0" * 64)


class TestRecordRepositoryWrites:
    def test_re_ingesting_an_identical_record_is_a_no_op(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Deterministic canonical IDs exist to make this free. A pipeline
        # reprocessing yesterday's Bronze must not double every row.
        repo = InMemoryRecordRepository[Rating]()
        record = rating(source, ingested_at)

        assert repo.add_all([record]) == 1
        assert repo.add_all([record]) == 0

    def test_a_refetch_with_new_provenance_but_unchanged_content_is_absorbed(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The routine case, not the edge case: a FULL_SNAPSHOT provider
        # (DATA_LAYER_DESIGN.md §8) republishes its whole dataset on every
        # run, so every unchanged row is re-fetched with a fresh
        # `retrieved_at` and a fresh `ingested_at` even though nothing about
        # the fact changed. Comparing every field, including that
        # provenance, would treat this as a conflict on every single row of
        # every single re-fetch -- the opposite of "silently absorbed".
        repo = InMemoryRecordRepository[Rating]()
        first_fetch = SourceRef(
            provider_id="football_data_co_uk", provider_native_id="X", retrieved_at=ingested_at
        )
        next_day = ingested_at + timedelta(days=1)
        second_fetch = SourceRef(
            provider_id="football_data_co_uk", provider_native_id="X", retrieved_at=next_day
        )

        assert repo.add_all([rating(first_fetch, ingested_at, value=1800.0)]) == 1
        assert repo.add_all([rating(second_fetch, next_day, value=1800.0)]) == 0

    def test_conflicting_contents_at_one_version_are_rejected(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Two different records claiming one identity at one version is
        # corruption, not duplication: one of them is wrong, and quietly
        # keeping either would propagate it into every downstream join.
        repo = InMemoryRecordRepository[Rating]()
        repo.add_all([rating(source, ingested_at, value=1800.0)])

        with pytest.raises(ImmutabilityError, match="must be a new record_version"):
            repo.add_all([rating(source, ingested_at, value=1900.0)])

    def test_a_correction_is_a_new_version_stored_alongside(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        repo = InMemoryRecordRepository[Rating]()
        repo.add_all([rating(source, ingested_at, value=1800.0, version=1)])

        assert repo.add_all([rating(source, ingested_at, value=1900.0, version=2)]) == 1

    def test_the_newest_version_wins_a_read(self, source: SourceRef, ingested_at: datetime) -> None:
        repo = InMemoryRecordRepository[Rating]()
        original = rating(source, ingested_at, value=1800.0, version=1)
        corrected = rating(source, ingested_at, value=1900.0, version=2)
        repo.add_all([original, corrected])

        stored = repo.get(original.canonical_id)

        assert stored is not None
        assert stored.value == 1900.0


class TestRecordRepositoryRequire:
    """Independent review finding: RecordRepository had no `require()`,
    unlike DatasetVersionRepository, leaving RecordNotFoundError declared in
    the exception hierarchy but never actually raised by any documented
    contract. Added for symmetry and for callers -- most importantly,
    resolving a canonical ID as a foreign key -- that need a dangling
    reference to fail at the point it was found rather than becoming a
    silent None three joins later.
    """

    def test_requiring_a_present_record_returns_it(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        repo = InMemoryRecordRepository[Rating]()
        record = rating(source, ingested_at)
        repo.add_all([record])

        assert repo.require(record.canonical_id) == record

    def test_requiring_an_absent_record_fails_loudly(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        repo = InMemoryRecordRepository[Rating]()

        with pytest.raises(RecordNotFoundError):
            repo.require(derive_canonical_id(EntityType.TEAM_RATING, "does-not-exist"))

    def test_requiring_a_record_not_yet_known_at_the_cutoff_fails_loudly(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Matches get()'s point-in-time semantics: a record that exists now
        # but did not as of an earlier cutoff must not be returned.
        repo = InMemoryRecordRepository[Rating]()
        record = rating(source, ingested_at)
        repo.add_all([record])

        with pytest.raises(RecordNotFoundError):
            repo.require(record.canonical_id, known_at=ingested_at - timedelta(days=1))


class TestRecordRepositoryPointInTimeReads:
    def test_a_record_is_invisible_before_it_was_ingested(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The property everything downstream depends on. A feature computed as
        # of Wednesday must not see a fact the system only learned on
        # Thursday, however long ago the underlying event happened.
        repo = InMemoryRecordRepository[Rating]()
        record = rating(source, ingested_at)
        repo.add_all([record])

        assert repo.get(record.canonical_id, known_at=ingested_at - timedelta(days=1)) is None

    def test_a_record_is_visible_at_the_instant_it_was_ingested(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The cutoff is inclusive: "known at T" includes what was learned at
        # exactly T. An exclusive boundary would silently drop records at the
        # edge of every window.
        repo = InMemoryRecordRepository[Rating]()
        record = rating(source, ingested_at)
        repo.add_all([record])

        assert repo.get(record.canonical_id, known_at=ingested_at) is not None

    def test_a_read_returns_the_version_current_at_the_cutoff(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Reconstructing what the system believed at a past moment — not what
        # it believes now about that moment.
        repo = InMemoryRecordRepository[Rating]()
        original = rating(source, ingested_at, value=1800.0, version=1)
        later = rating(source, ingested_at + timedelta(days=7), value=1900.0, version=2)
        repo.add_all([original, later])

        as_known_then = repo.get(original.canonical_id, known_at=ingested_at)

        assert as_known_then is not None
        assert as_known_then.value == 1800.0

    def test_an_unfiltered_read_returns_everything_known_now(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        repo = InMemoryRecordRepository[Rating]()
        repo.add_all(
            [
                rating(source, ingested_at, team="Arsenal"),
                rating(source, ingested_at, team="Chelsea"),
            ]
        )

        assert len(list(repo.iter_records())) == 2

    def test_streaming_never_yields_two_versions_of_one_entity(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # A caller receiving both versions would double-count the entity in
        # any aggregate, and the error is invisible in the result.
        repo = InMemoryRecordRepository[Rating]()
        repo.add_all(
            [
                rating(source, ingested_at, value=1800.0, version=1),
                rating(source, ingested_at, value=1900.0, version=2),
            ]
        )

        streamed = list(repo.iter_records())

        assert len(streamed) == 1
        assert streamed[0].value == 1900.0

    def test_streaming_respects_the_cutoff(self, source: SourceRef, ingested_at: datetime) -> None:
        repo = InMemoryRecordRepository[Rating]()
        repo.add_all(
            [
                rating(source, ingested_at, team="Arsenal"),
                rating(source, ingested_at + timedelta(days=7), team="Chelsea"),
            ]
        )

        known_then = list(repo.iter_records(known_at=ingested_at))

        assert [record.team for record in known_then] == ["Arsenal"]


class TestDatasetVersionRepository:
    def _version(
        self, ingested_at: datetime, *, version_id: str = "gold-2026-08-02", rows: int = 380
    ) -> DatasetVersion:
        return DatasetVersion(
            version_id=version_id,
            dataset_name="fixtures",
            created_at=ingested_at,
            schema_version="1",
            row_count=rows,
        )

    def test_registering_is_idempotent(
        self, versions: InMemoryDatasetVersionRepository, ingested_at: datetime
    ) -> None:
        versions.register(self._version(ingested_at))
        versions.register(self._version(ingested_at))

        assert versions.get("gold-2026-08-02") is not None

    def test_a_version_identifier_cannot_be_reused_for_different_data(
        self, versions: InMemoryDatasetVersionRepository, ingested_at: datetime
    ) -> None:
        # A reusable version identifier points two runs at different data
        # while both claim reproducibility — the exact failure this registry
        # exists to prevent.
        versions.register(self._version(ingested_at, rows=380))

        with pytest.raises(ImmutabilityError, match="never be reused"):
            versions.register(self._version(ingested_at, rows=381))

    def test_an_absent_version_reads_as_none(
        self, versions: InMemoryDatasetVersionRepository
    ) -> None:
        assert versions.get("does-not-exist") is None

    def test_requiring_an_absent_version_fails_loudly(
        self, versions: InMemoryDatasetVersionRepository
    ) -> None:
        # A backtest pinned to a version that no longer exists must stop, not
        # silently fall back to whatever is available.
        with pytest.raises(DatasetVersionError, match="does-not-exist"):
            versions.require("does-not-exist")

    def test_latest_returns_the_most_recent_snapshot(
        self, versions: InMemoryDatasetVersionRepository, ingested_at: datetime
    ) -> None:
        versions.register(self._version(ingested_at, version_id="older"))
        versions.register(self._version(ingested_at + timedelta(days=1), version_id="newer"))

        latest = versions.latest("fixtures")

        assert latest is not None
        assert latest.version_id == "newer"

    def test_latest_is_scoped_to_one_dataset(
        self, versions: InMemoryDatasetVersionRepository, ingested_at: datetime
    ) -> None:
        versions.register(self._version(ingested_at, version_id="fixtures-v1"))

        assert versions.latest("odds") is None

    def test_lineage_records_the_payloads_behind_a_snapshot(self, ingested_at: datetime) -> None:
        # What makes lineage a query rather than an archaeology project.
        version = DatasetVersion(
            version_id="gold-1",
            dataset_name="fixtures",
            created_at=ingested_at,
            schema_version="1",
            row_count=380,
            source_content_hashes=("a" * 64, "b" * 64),
        )

        assert len(version.source_content_hashes) == 2

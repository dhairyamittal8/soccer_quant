"""Tests for soccer_quant.data.storage.duckdb_parquet.

`tests/unit/data/storage/test_storage_ports.py` already pins the repository
*contract* against in-memory fakes. What is genuinely new and risky here is
persistence itself: does a payload round-trip through a real Parquet file
byte-for-byte, does a timestamp survive the trip with its timezone intact,
does an empty directory behave rather than crash `read_parquet`, and does a
second repository instance pointed at the same directory see what the first
one wrote. Those are what these tests target, rather than re-proving every
contract nuance the in-memory fakes already cover.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar

import pytest

from soccer_quant.core.exceptions import ImmutabilityError, RecordNotFoundError
from soccer_quant.core.identifiers import EntityType, NaturalKeyPart, derive_canonical_id
from soccer_quant.data.providers.ports import DatasetType, RawBatch
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.storage.duckdb_parquet import (
    DuckDbParquetBronzeRepository,
    DuckDbParquetQuarantineRepository,
    DuckDbParquetRecordRepository,
)
from soccer_quant.data.validation.boundary import QuarantinedRecord, QuarantineReason


def batch(
    *,
    payload: bytes = b"payload",
    provider_id: str = "football_data_co_uk",
    dataset: DatasetType = DatasetType.FIXTURES,
    fetched_at: datetime | None = None,
    request_meta: dict[str, str] | None = None,
) -> RawBatch:
    return RawBatch(
        provider_id=provider_id,
        dataset=dataset,
        fetched_at=fetched_at or datetime(2026, 8, 2, 12, 0, tzinfo=UTC),
        payload=payload,
        request_meta=request_meta or {},
    )


class TestBronzeRepository:
    def test_a_new_payload_is_stored_and_reported_as_new(self, tmp_path: Path) -> None:
        repo = DuckDbParquetBronzeRepository(tmp_path)

        assert repo.add(batch(payload=b"first")) is True

    def test_an_identical_payload_is_reported_as_already_held(self, tmp_path: Path) -> None:
        repo = DuckDbParquetBronzeRepository(tmp_path)
        repo.add(batch(payload=b"same"))

        assert repo.add(batch(payload=b"same")) is False

    def test_contains_reflects_what_was_actually_stored(self, tmp_path: Path) -> None:
        repo = DuckDbParquetBronzeRepository(tmp_path)
        stored = batch(payload=b"held")
        repo.add(stored)

        assert repo.contains(stored.provider_id, stored.dataset, stored.content_hash)
        assert not repo.contains(stored.provider_id, stored.dataset, "0" * 64)

    def test_a_batch_never_fetched_reports_as_absent(self, tmp_path: Path) -> None:
        repo = DuckDbParquetBronzeRepository(tmp_path)

        assert repo.contains("nobody", DatasetType.FIXTURES, "0" * 64) is False
        assert list(repo.iter_batches()) == []

    def test_non_utf8_payload_bytes_round_trip_exactly(self, tmp_path: Path) -> None:
        # The reason payload is a BLOB column, not JSON: this must survive
        # untouched, the same guarantee football-data.co.uk's cp1252 fallback
        # depends on further upstream.
        repo = DuckDbParquetBronzeRepository(tmp_path)
        raw = "Café FC".encode("cp1252")
        repo.add(batch(payload=raw))

        [stored] = list(repo.iter_batches())

        assert stored.payload == raw

    def test_request_meta_round_trips(self, tmp_path: Path) -> None:
        repo = DuckDbParquetBronzeRepository(tmp_path)
        repo.add(batch(request_meta={"season_label": "2025-2026"}))

        [stored] = list(repo.iter_batches())

        assert stored.request_meta == {"season_label": "2025-2026"}

    def test_fetched_at_survives_the_trip_as_utc(self, tmp_path: Path) -> None:
        repo = DuckDbParquetBronzeRepository(tmp_path)
        when = datetime(2026, 8, 2, 12, 30, tzinfo=UTC)
        repo.add(batch(fetched_at=when))

        [stored] = list(repo.iter_batches())

        assert stored.fetched_at == when

    def test_replay_is_ordered_oldest_first_across_files(self, tmp_path: Path) -> None:
        repo = DuckDbParquetBronzeRepository(tmp_path)
        base = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
        repo.add(batch(payload=b"third", fetched_at=base + timedelta(days=2)))
        repo.add(batch(payload=b"first", fetched_at=base))
        repo.add(batch(payload=b"second", fetched_at=base + timedelta(days=1)))

        assert [b.payload for b in repo.iter_batches()] == [b"first", b"second", b"third"]

    def test_replay_can_be_narrowed_by_provider_dataset_and_time_window(
        self, tmp_path: Path
    ) -> None:
        repo = DuckDbParquetBronzeRepository(tmp_path)
        base = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
        repo.add(
            batch(payload=b"a", provider_id="one", dataset=DatasetType.FIXTURES, fetched_at=base)
        )
        repo.add(
            batch(
                payload=b"b",
                provider_id="one",
                dataset=DatasetType.FIXTURES,
                fetched_at=base + timedelta(days=10),
            )
        )
        repo.add(
            batch(payload=b"c", provider_id="two", dataset=DatasetType.FIXTURES, fetched_at=base)
        )

        selected = list(
            repo.iter_batches(
                provider_id="one",
                dataset=DatasetType.FIXTURES,
                fetched_until=base + timedelta(days=1),
            )
        )

        assert [b.payload for b in selected] == [b"a"]

    def test_replay_can_be_narrowed_by_a_lower_time_bound(self, tmp_path: Path) -> None:
        repo = DuckDbParquetBronzeRepository(tmp_path)
        base = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
        repo.add(batch(payload=b"old", fetched_at=base))
        repo.add(batch(payload=b"new", fetched_at=base + timedelta(days=10)))

        selected = list(repo.iter_batches(fetched_from=base + timedelta(days=1)))

        assert [b.payload for b in selected] == [b"new"]

    def test_a_second_repository_instance_sees_what_the_first_wrote(self, tmp_path: Path) -> None:
        DuckDbParquetBronzeRepository(tmp_path).add(batch(payload=b"persisted"))

        reopened = DuckDbParquetBronzeRepository(tmp_path)

        assert [b.payload for b in reopened.iter_batches()] == [b"persisted"]


class Rating(CanonicalRecord):
    """A minimal record type, so the repository contract can be exercised
    without depending on a real domain schema."""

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


@pytest.fixture
def ratings(tmp_path: Path) -> DuckDbParquetRecordRepository[Rating]:
    return DuckDbParquetRecordRepository(tmp_path, Rating)


class TestRecordRepository:
    def test_a_new_record_is_stored(
        self,
        ratings: DuckDbParquetRecordRepository[Rating],
        source: SourceRef,
        ingested_at: datetime,
    ) -> None:
        assert ratings.add_all([rating(source, ingested_at)]) == 1
        assert ratings.get(rating(source, ingested_at).canonical_id) is not None

    def test_an_empty_batch_stores_nothing(
        self, ratings: DuckDbParquetRecordRepository[Rating]
    ) -> None:
        assert ratings.add_all([]) == 0

    def test_re_ingesting_an_identical_record_is_a_no_op(
        self,
        ratings: DuckDbParquetRecordRepository[Rating],
        source: SourceRef,
        ingested_at: datetime,
    ) -> None:
        record = rating(source, ingested_at)
        ratings.add_all([record])

        assert ratings.add_all([record]) == 0

    def test_conflicting_contents_at_one_version_are_rejected(
        self,
        ratings: DuckDbParquetRecordRepository[Rating],
        source: SourceRef,
        ingested_at: datetime,
    ) -> None:
        ratings.add_all([rating(source, ingested_at, value=1800.0)])

        with pytest.raises(ImmutabilityError, match="must be a new record_version"):
            ratings.add_all([rating(source, ingested_at, value=1900.0)])

    def test_a_correction_is_a_new_version_stored_alongside(
        self,
        ratings: DuckDbParquetRecordRepository[Rating],
        source: SourceRef,
        ingested_at: datetime,
    ) -> None:
        ratings.add_all([rating(source, ingested_at, value=1800.0, version=1)])

        assert ratings.add_all([rating(source, ingested_at, value=1900.0, version=2)]) == 1

    def test_the_newest_version_wins_a_read(
        self,
        ratings: DuckDbParquetRecordRepository[Rating],
        source: SourceRef,
        ingested_at: datetime,
    ) -> None:
        original = rating(source, ingested_at, value=1800.0, version=1)
        corrected = rating(source, ingested_at, value=1900.0, version=2)
        ratings.add_all([original, corrected])

        stored = ratings.get(original.canonical_id)

        assert stored is not None
        assert stored.value == 1900.0

    def test_a_record_is_invisible_before_it_was_ingested(
        self,
        ratings: DuckDbParquetRecordRepository[Rating],
        source: SourceRef,
        ingested_at: datetime,
    ) -> None:
        record = rating(source, ingested_at)
        ratings.add_all([record])

        assert ratings.get(record.canonical_id, known_at=ingested_at - timedelta(days=1)) is None

    def test_requiring_an_absent_record_fails_loudly(
        self, ratings: DuckDbParquetRecordRepository[Rating]
    ) -> None:
        with pytest.raises(RecordNotFoundError):
            ratings.require(derive_canonical_id(EntityType.TEAM_RATING, "does-not-exist"))

    def test_requiring_a_present_record_returns_it(
        self,
        ratings: DuckDbParquetRecordRepository[Rating],
        source: SourceRef,
        ingested_at: datetime,
    ) -> None:
        record = rating(source, ingested_at)
        ratings.add_all([record])

        assert ratings.require(record.canonical_id) == record

    def test_streaming_respects_the_known_at_cutoff(
        self,
        ratings: DuckDbParquetRecordRepository[Rating],
        source: SourceRef,
        ingested_at: datetime,
    ) -> None:
        ratings.add_all(
            [
                rating(source, ingested_at, team="Arsenal"),
                rating(source, ingested_at + timedelta(days=7), team="Chelsea"),
            ]
        )

        known_then = list(ratings.iter_records(known_at=ingested_at))

        assert [record.team for record in known_then] == ["Arsenal"]

    def test_streaming_never_yields_two_versions_of_one_entity(
        self,
        ratings: DuckDbParquetRecordRepository[Rating],
        source: SourceRef,
        ingested_at: datetime,
    ) -> None:
        ratings.add_all(
            [
                rating(source, ingested_at, value=1800.0, version=1),
                rating(source, ingested_at, value=1900.0, version=2),
            ]
        )

        streamed = list(ratings.iter_records())

        assert len(streamed) == 1
        assert streamed[0].value == 1900.0

    def test_different_entity_types_are_isolated_in_separate_directories(
        self, tmp_path: Path, source: SourceRef, ingested_at: datetime
    ) -> None:
        ratings_repo = DuckDbParquetRecordRepository(tmp_path, Rating)
        ratings_repo.add_all([rating(source, ingested_at, team="Arsenal")])

        other_type_repo: DuckDbParquetRecordRepository[Rating] = DuckDbParquetRecordRepository(
            tmp_path / "unrelated", Rating
        )

        assert list(other_type_repo.iter_records()) == []

    def test_a_second_repository_instance_sees_what_the_first_wrote(
        self, tmp_path: Path, source: SourceRef, ingested_at: datetime
    ) -> None:
        DuckDbParquetRecordRepository(tmp_path, Rating).add_all([rating(source, ingested_at)])

        reopened: DuckDbParquetRecordRepository[Rating] = DuckDbParquetRecordRepository(
            tmp_path, Rating
        )

        assert len(list(reopened.iter_records())) == 1


def quarantined(
    *,
    provider_id: str = "football_data_co_uk",
    dataset: DatasetType = DatasetType.MATCH_RESULTS,
    reason: QuarantineReason = QuarantineReason.INVALID_VALUE,
    candidate: dict[str, object] | None = None,
    quarantined_at: datetime | None = None,
) -> QuarantinedRecord:
    return QuarantinedRecord(
        provider_id=provider_id,
        dataset=dataset,
        reason=reason,
        detail="a garbled value",
        candidate=candidate or {"full_time": {"home": "abc", "away": "1"}},
        quarantined_at=quarantined_at or datetime(2026, 8, 2, 12, 0, tzinfo=UTC),
    )


class TestQuarantineRepository:
    def test_stored_records_are_counted(self, tmp_path: Path) -> None:
        repo = DuckDbParquetQuarantineRepository(tmp_path)

        assert repo.add_all([quarantined(), quarantined()]) == 2
        assert repo.count() == 2

    def test_an_empty_batch_stores_nothing(self, tmp_path: Path) -> None:
        repo = DuckDbParquetQuarantineRepository(tmp_path)

        assert repo.add_all([]) == 0
        assert repo.count() == 0

    def test_records_are_filterable_by_provider_dataset_and_reason(self, tmp_path: Path) -> None:
        repo = DuckDbParquetQuarantineRepository(tmp_path)
        repo.add_all(
            [
                quarantined(provider_id="a", reason=QuarantineReason.MISSING_FIELD),
                quarantined(provider_id="a", reason=QuarantineReason.INVALID_VALUE),
                quarantined(provider_id="b", reason=QuarantineReason.MISSING_FIELD),
            ]
        )

        assert repo.count(provider_id="a") == 2
        assert repo.count(provider_id="a", reason=QuarantineReason.MISSING_FIELD) == 1
        assert next(iter(repo.iter_records(provider_id="b"))).provider_id == "b"

    def test_records_are_filterable_by_dataset(self, tmp_path: Path) -> None:
        repo = DuckDbParquetQuarantineRepository(tmp_path)
        repo.add_all(
            [
                quarantined(dataset=DatasetType.MATCH_RESULTS),
                quarantined(dataset=DatasetType.MATCH_ODDS_HISTORICAL),
            ]
        )

        assert repo.count(dataset=DatasetType.MATCH_RESULTS) == 1

    def test_the_candidate_payload_round_trips_including_nested_values(
        self, tmp_path: Path
    ) -> None:
        repo = DuckDbParquetQuarantineRepository(tmp_path)
        candidate: dict[str, object] = {
            "fixture_id": "fixture-abc123",
            "full_time": {"home": "abc", "away": "1"},
        }
        repo.add_all([quarantined(candidate=candidate)])

        [stored] = list(repo.iter_records())

        assert stored.candidate == candidate

    def test_an_empty_directory_yields_no_records(self, tmp_path: Path) -> None:
        repo = DuckDbParquetQuarantineRepository(tmp_path)

        assert list(repo.iter_records()) == []
        assert repo.count() == 0

"""Tests for soccer_quant.data.ingestion.pipeline.

`ingest` is the glue between a `DataProvider` and the three repositories a
Bronze-to-Silver run touches, so what matters here is that the glue is
correct at each seam: the raw payload always lands in Bronze, a candidate
that fails validation is quarantined rather than dropped, and `ingested_at`
— which no provider's `parse` can supply, since it must stay pure — is
stamped on by the pipeline rather than left missing.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from datetime import UTC, datetime
from typing import Any, ClassVar

import pytest

from soccer_quant.core.identifiers import CanonicalId, EntityType, NaturalKeyPart
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.ingestion.pipeline import ingest
from soccer_quant.data.providers.ports import (
    CachePolicy,
    CandidateRecord,
    ComplianceFlag,
    DatasetType,
    FetchParams,
    ProviderTier,
    RateLimitPolicy,
    RawBatch,
    UpdatePattern,
)
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.validation.boundary import QuarantinedRecord, QuarantineReason

FETCHED_AT = datetime(2026, 8, 2, 11, 0, tzinfo=UTC)


class Rating(CanonicalRecord):
    """A minimal record type, so the pipeline can be exercised without
    depending on a real domain schema."""

    entity_type: ClassVar[EntityType] = EntityType.TEAM_RATING

    team: str
    value: float

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.team,)


class FakeProvider:
    """A `DataProvider` whose `parse` returns whatever candidates a test wants.

    `fetch_raw` ignores `params` entirely — the pipeline under test never
    inspects them, so this fake only needs to satisfy the protocol shape.
    """

    provider_id = "fake_provider"
    tier = ProviderTier.FREE
    compliance_flag = ComplianceFlag.CLEAR
    supported_datasets = frozenset({DatasetType.TEAM_RATING})

    def __init__(self, candidates: Sequence[CandidateRecord], *, payload: bytes = b"raw") -> None:
        self._candidates = candidates
        self._payload = payload

    def rate_limit_policy(self, dataset: DatasetType) -> RateLimitPolicy:
        return RateLimitPolicy(max_requests=1, per_seconds=1.0)

    def cache_policy(self, dataset: DatasetType) -> CachePolicy:
        return CachePolicy()

    def update_pattern(self, dataset: DatasetType) -> UpdatePattern:
        return UpdatePattern.FULL_SNAPSHOT

    def fetch_raw(self, dataset: DatasetType, params: FetchParams) -> RawBatch:
        return RawBatch(
            provider_id=self.provider_id,
            dataset=dataset,
            fetched_at=FETCHED_AT,
            payload=self._payload,
        )

    def parse(self, raw: RawBatch) -> Sequence[CandidateRecord]:
        return self._candidates


class InMemoryBronzeRepository:
    def __init__(self) -> None:
        self.batches: list[RawBatch] = []

    def add(self, batch: RawBatch) -> bool:
        if any(b.content_hash == batch.content_hash for b in self.batches):
            return False
        self.batches.append(batch)
        return True

    def contains(self, provider_id: str, dataset: DatasetType, content_hash: str) -> bool:
        return any(b.content_hash == content_hash for b in self.batches)

    def iter_batches(
        self,
        *,
        provider_id: str | None = None,
        dataset: DatasetType | None = None,
        fetched_from: datetime | None = None,
        fetched_until: datetime | None = None,
    ) -> Iterator[RawBatch]:
        yield from self.batches


class InMemoryRecordRepository[RecordT: CanonicalRecord]:
    def __init__(self) -> None:
        self.records: list[RecordT] = []

    def add_all(self, records: Iterable[RecordT]) -> int:
        added = list(records)
        self.records.extend(added)
        return len(added)

    def get(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT | None:
        for record in self.records:
            if record.canonical_id == canonical_id:
                return record
        return None

    def require(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT:
        record = self.get(canonical_id, known_at=known_at)
        assert record is not None
        return record

    def iter_records(self, *, known_at: datetime | None = None) -> Iterator[RecordT]:
        yield from self.records


class InMemoryQuarantineRepository:
    def __init__(self) -> None:
        self.records: list[QuarantinedRecord] = []

    def add_all(self, records: Iterable[QuarantinedRecord]) -> int:
        added = list(records)
        self.records.extend(added)
        return len(added)

    def iter_records(
        self,
        *,
        provider_id: str | None = None,
        dataset: DatasetType | None = None,
        reason: QuarantineReason | None = None,
    ) -> Iterator[QuarantinedRecord]:
        yield from self.records

    def count(
        self,
        *,
        provider_id: str | None = None,
        dataset: DatasetType | None = None,
        reason: QuarantineReason | None = None,
    ) -> int:
        return len(self.records)


@pytest.fixture
def source() -> SourceRef:
    return SourceRef(
        provider_id="fake_provider",
        provider_native_id="native-1",
        retrieved_at=FETCHED_AT,
    )


@pytest.fixture
def ingested_at() -> UtcDatetime:
    return datetime(2026, 8, 2, 12, 0, tzinfo=UTC)


def _ingest(
    candidates: Sequence[CandidateRecord],
    ingested_at: UtcDatetime,
    *,
    payload: bytes = b"raw",
) -> tuple[
    Any, InMemoryBronzeRepository, InMemoryRecordRepository[Rating], InMemoryQuarantineRepository
]:
    bronze = InMemoryBronzeRepository()
    records = InMemoryRecordRepository[Rating]()
    quarantine = InMemoryQuarantineRepository()
    outcome = ingest(
        FakeProvider(candidates, payload=payload),
        DatasetType.TEAM_RATING,
        FetchParams(),
        record_type=Rating,
        bronze=bronze,
        records=records,
        quarantine=quarantine,
        ingested_at=ingested_at,
    )
    return outcome, bronze, records, quarantine


class TestIngest:
    def test_a_valid_candidate_reaches_silver(
        self, source: SourceRef, ingested_at: UtcDatetime
    ) -> None:
        outcome, _bronze, records, quarantine = _ingest(
            [{"team": "Arsenal", "value": 1800.0, "sources": (source,)}], ingested_at
        )

        assert [r.team for r in records.records] == ["Arsenal"]
        assert outcome.accepted[0].ingested_at == ingested_at
        assert quarantine.records == []

    def test_ingested_at_is_stamped_by_the_pipeline_not_the_candidate(
        self, source: SourceRef, ingested_at: UtcDatetime
    ) -> None:
        # The candidate carries no `ingested_at` at all — matching what a
        # real adapter's `parse` produces, since `parse` must stay pure and
        # has no clock to consult.
        candidate = {"team": "Arsenal", "value": 1800.0, "sources": (source,)}
        assert "ingested_at" not in candidate

        outcome, *_ = _ingest([candidate], ingested_at)

        assert outcome.accepted[0].ingested_at == ingested_at

    def test_the_raw_payload_is_stored_to_bronze(
        self, source: SourceRef, ingested_at: UtcDatetime
    ) -> None:
        _outcome, bronze, _records, _quarantine = _ingest(
            [{"team": "Arsenal", "value": 1800.0, "sources": (source,)}],
            ingested_at,
            payload=b"season csv bytes",
        )

        assert [b.payload for b in bronze.batches] == [b"season csv bytes"]

    def test_an_invalid_candidate_is_quarantined_not_dropped(
        self, source: SourceRef, ingested_at: UtcDatetime
    ) -> None:
        # `value` is missing entirely, so this fails validation.
        outcome, _bronze, records, quarantine = _ingest(
            [{"team": "Arsenal", "sources": (source,)}], ingested_at
        )

        assert records.records == []
        assert outcome.quarantined[0].reason == QuarantineReason.MISSING_FIELD
        assert quarantine.records == [outcome.quarantined[0]]

    def test_bronze_is_written_even_when_every_candidate_is_quarantined(
        self, source: SourceRef, ingested_at: UtcDatetime
    ) -> None:
        _outcome, bronze, records, _quarantine = _ingest(
            [{"team": "Arsenal", "sources": (source,)}], ingested_at
        )

        assert len(bronze.batches) == 1
        assert records.records == []

    def test_quarantined_records_are_attributed_to_the_bronze_payload(
        self, source: SourceRef, ingested_at: UtcDatetime
    ) -> None:
        outcome, bronze, _records, _quarantine = _ingest(
            [{"team": "Arsenal", "sources": (source,)}], ingested_at
        )

        assert outcome.quarantined[0].source_content_hash == bronze.batches[0].content_hash

"""Tests for soccer_quant.data.schemas.envelope.

The envelope carries three guarantees the rest of the platform assumes without
re-checking: a record's identifier always describes its contents, a record
always knows where it came from, and every timestamp is unambiguous. Each has
a failure mode that is silent rather than loud — a mismatched ID corrupts
joins, missing provenance makes a discrepancy uninvestigable, and a naive
datetime shifts a point-in-time cutoff without raising anything — so the tests
here are mostly about what construction *refuses*.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import ClassVar

import pytest
from pydantic import ValidationError

from soccer_quant.core.identifiers import (
    CanonicalId,
    EntityType,
    NaturalKeyPart,
    derive_canonical_id,
)
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef, TemporalRecord


class _Thing(CanonicalRecord):
    """A minimal concrete record, so the base class can be tested directly."""

    entity_type: ClassVar[EntityType] = EntityType.TEAM

    name: str

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.name,)


class _Event(TemporalRecord):
    """A minimal concrete temporal record."""

    entity_type: ClassVar[EntityType] = EntityType.FIXTURE

    name: str
    occurred_at: datetime

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.name,)

    @property
    def event_time(self) -> datetime:
        return self.occurred_at


class TestCanonicalIdDerivation:
    def test_id_is_derived_when_not_supplied(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Callers never compute an identifier, so they cannot get it wrong and
        # cannot forget.
        record = _Thing(name="Arsenal", ingested_at=ingested_at, sources=(source,))

        assert record.canonical_id == derive_canonical_id(EntityType.TEAM, "Arsenal")

    def test_a_matching_supplied_id_is_accepted(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Deserialization supplies the stored ID; it must round-trip.
        expected = derive_canonical_id(EntityType.TEAM, "Arsenal")

        record = _Thing(
            canonical_id=expected,
            name="Arsenal",
            ingested_at=ingested_at,
            sources=(source,),
        )

        assert record.canonical_id == expected

    def test_a_mismatched_supplied_id_is_rejected(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The ID is what every downstream join uses, so a record whose
        # identity and payload have drifted apart would corrupt features and
        # predictions silently. Catch it at the boundary instead.
        with pytest.raises(ValidationError, match="does not match natural key"):
            _Thing(
                canonical_id=CanonicalId("team-deadbeefdeadbeefdeadbeef"),
                name="Arsenal",
                ingested_at=ingested_at,
                sources=(source,),
            )

    def test_records_round_trip_through_serialization(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        record = _Thing(name="Arsenal", ingested_at=ingested_at, sources=(source,))

        restored = _Thing.model_validate(record.model_dump())

        assert restored == record

    def test_equal_content_yields_equal_identity(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Re-ingesting the same fact must not mint a second entity, however
        # much later it is re-ingested.
        first = _Thing(name="Arsenal", ingested_at=ingested_at, sources=(source,))
        later = _Thing(
            name="Arsenal",
            ingested_at=ingested_at + timedelta(days=30),
            sources=(source,),
        )

        assert first.canonical_id == later.canonical_id


class TestContentEquals:
    """Independent review finding: write-conflict checks must not compare
    provenance. `sources[].retrieved_at` and `ingested_at` legitimately
    differ on every re-fetch of unchanged data, and `RecordRepository.add_all`
    / `validate_records` both rely on `content_equals` rather than `==` to
    avoid treating a routine re-fetch as a conflict.
    """

    def test_records_differing_only_in_provenance_are_content_equal(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        refetched_source = SourceRef(
            provider_id=source.provider_id,
            provider_native_id=source.provider_native_id,
            retrieved_at=ingested_at + timedelta(days=1),
        )
        original = _Thing(name="Arsenal", ingested_at=ingested_at, sources=(source,))
        refetched = _Thing(
            name="Arsenal",
            ingested_at=ingested_at + timedelta(days=1),
            sources=(refetched_source,),
        )

        # Full equality correctly sees these as different objects...
        assert original != refetched
        # ...but they describe the same fact, which is the comparison a
        # write-conflict check must actually make.
        assert original.content_equals(refetched)

    def test_records_differing_in_substance_are_not_content_equal(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        original = _Thing(name="Arsenal", ingested_at=ingested_at, sources=(source,))
        different_entity = _Thing(name="Chelsea", ingested_at=ingested_at, sources=(source,))

        assert not original.content_equals(different_entity)

    def test_a_record_is_content_equal_to_itself(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        record = _Thing(name="Arsenal", ingested_at=ingested_at, sources=(source,))

        assert record.content_equals(record)


class TestEnvelopeInvariants:
    def test_a_record_must_declare_at_least_one_source(self, ingested_at: datetime) -> None:
        # A record with no provenance cannot be audited, reconciled, or
        # explained; its presence in the store would be unaccountable.
        with pytest.raises(ValidationError):
            _Thing(name="Arsenal", ingested_at=ingested_at, sources=())

    def test_records_are_frozen(self, source: SourceRef, ingested_at: datetime) -> None:
        # Corrections are new versions, never edits — that is what keeps
        # history reconstructable.
        record = _Thing(name="Arsenal", ingested_at=ingested_at, sources=(source,))

        with pytest.raises(ValidationError):
            record.name = "Chelsea"  # type: ignore[misc]

    def test_record_version_starts_at_one_and_cannot_be_zero(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        record = _Thing(name="Arsenal", ingested_at=ingested_at, sources=(source,))
        assert record.record_version == 1

        with pytest.raises(ValidationError):
            _Thing(
                name="Arsenal",
                ingested_at=ingested_at,
                sources=(source,),
                record_version=0,
            )

    def test_unknown_fields_are_rejected(self, source: SourceRef, ingested_at: datetime) -> None:
        # A provider field that was never mapped must fail loudly rather than
        # being silently dropped on the floor.
        with pytest.raises(ValidationError):
            _Thing(
                name="Arsenal",
                ingested_at=ingested_at,
                sources=(source,),
                unmapped_provider_field="x",  # type: ignore[call-arg]
            )

    def test_the_abstract_base_cannot_be_instantiated(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        with pytest.raises(TypeError):
            CanonicalRecord(ingested_at=ingested_at, sources=(source,))  # type: ignore[abstract]


class TestTimestampHandling:
    def test_naive_timestamps_are_rejected(self, source: SourceRef) -> None:
        # The failure this prevents: a provider reports local time, nobody
        # notices, and every point-in-time cutoff for that record is off by
        # hours. That is a lookahead bug, and lookahead bugs inflate backtests
        # without ever failing a test.
        with pytest.raises(ValidationError, match="naive datetime"):
            _Thing(
                name="Arsenal",
                ingested_at=datetime(2026, 8, 2, 12, 0),
                sources=(source,),
            )

    def test_aware_timestamps_are_converted_to_utc(self, source: SourceRef) -> None:
        # An explicit offset is unambiguous information, so it is converted
        # rather than rejected — there is nothing to guess.
        cet = timezone(timedelta(hours=2))

        record = _Thing(
            name="Arsenal",
            ingested_at=datetime(2026, 8, 2, 14, 0, tzinfo=cet),
            sources=(source,),
        )

        assert record.ingested_at == datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
        assert record.ingested_at.tzinfo is UTC

    def test_source_retrieval_time_is_also_utc_enforced(self) -> None:
        with pytest.raises(ValidationError, match="naive datetime"):
            SourceRef(
                provider_id="understat",
                provider_native_id="1234",
                retrieved_at=datetime(2026, 8, 2, 12, 0),
            )


class TestTemporalRecord:
    def test_event_time_is_exposed_uniformly(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Point-in-time logic must not need to know which entity it holds.
        kickoff = datetime(2026, 8, 15, 14, 0, tzinfo=UTC)

        event = _Event(
            name="arsenal-chelsea",
            occurred_at=kickoff,
            ingested_at=ingested_at,
            sources=(source,),
        )

        assert event.event_time == kickoff

    def test_event_time_is_independent_of_ingestion_time(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The whole point of bitemporality: a fact can become true long before
        # we learn it, and only `ingested_at` answers "what did we know, and
        # when".
        event = _Event(
            name="arsenal-chelsea",
            occurred_at=datetime(2020, 1, 1, tzinfo=UTC),
            ingested_at=ingested_at,
            sources=(source,),
        )

        assert event.event_time < event.ingested_at

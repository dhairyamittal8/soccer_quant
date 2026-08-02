"""Tests for soccer_quant.data.validation.boundary.

The behaviour under test is mostly what does *not* happen: bad data does not
raise, does not abort a batch, and above all does not disappear. The failure
this layer exists to prevent is silent — a provider renames a column, rows
start failing, they vanish, and the pipeline keeps reporting success until a
model is trained on a quietly truncated dataset.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import pytest

from soccer_quant.core.identifiers import EntityType, NaturalKeyPart
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.providers.ports import DatasetType
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.validation.boundary import (
    QuarantineReason,
    ValidationOutcome,
    summarise,
    validate_records,
)

QUARANTINED_AT = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)


class Rating(CanonicalRecord):
    """A minimal record type with one range-constrained field."""

    entity_type: ClassVar[EntityType] = EntityType.TEAM_RATING

    team: str
    value: float

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.team,)


def candidate(source: SourceRef, ingested_at: datetime, **overrides: Any) -> dict[str, Any]:
    return {
        "team": "Arsenal",
        "value": 1800.0,
        "ingested_at": ingested_at,
        "sources": (source,),
        **overrides,
    }


def validate(candidates: list[dict[str, Any]]) -> ValidationOutcome[Rating]:
    return validate_records(
        Rating,
        candidates,
        provider_id="football_data_co_uk",
        dataset=DatasetType.TEAM_RATING,
        quarantined_at=QUARANTINED_AT,
    )


class TestPartitioning:
    def test_valid_candidates_become_records(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        outcome = validate([candidate(source, ingested_at)])

        assert len(outcome.accepted) == 1
        assert outcome.accepted[0].team == "Arsenal"
        assert outcome.quarantined == ()

    def test_one_bad_candidate_does_not_abort_the_batch(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The reason validation failures are values rather than exceptions: a
        # raise would discard ten thousand good rows because one was bad.
        outcome = validate(
            [
                candidate(source, ingested_at, team="Arsenal"),
                candidate(source, ingested_at, team="Chelsea", value="not a number"),
                candidate(source, ingested_at, team="Liverpool"),
            ]
        )

        assert len(outcome.accepted) == 2
        assert len(outcome.quarantined) == 1

    def test_bad_data_never_raises(self, source: SourceRef, ingested_at: datetime) -> None:
        # A provider serving a malformed row is expected, recurring, and
        # countable — not exceptional.
        outcome = validate([{"nonsense": True}])

        assert outcome.accepted == ()
        assert len(outcome.quarantined) == 1

    def test_an_empty_batch_is_handled(self) -> None:
        outcome = validate([])

        assert outcome.total == 0
        assert outcome.rejection_rate == 0.0


class TestQuarantineIsNotDiscarding:
    def test_the_original_candidate_is_retained(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The usual response to a quarantine spike is to fix the adapter and
        # reprocess, which is only possible if what the adapter produced was
        # kept.
        outcome = validate([candidate(source, ingested_at, value="not a number")])

        assert outcome.quarantined[0].candidate["value"] == "not a number"
        assert outcome.quarantined[0].candidate["team"] == "Arsenal"

    def test_failures_are_attributed_to_their_provider(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Without attribution, a quarantine count cannot tell you which
        # adapter needs maintenance.
        outcome = validate([candidate(source, ingested_at, value="not a number")])

        assert outcome.quarantined[0].provider_id == "football_data_co_uk"
        assert outcome.quarantined[0].dataset is DatasetType.TEAM_RATING

    def test_the_underlying_error_is_preserved(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        outcome = validate([candidate(source, ingested_at, value="not a number")])

        assert "value" in outcome.quarantined[0].detail

    def test_the_source_payload_can_be_traced(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Closes the loop: a quarantined record leads back to the exact
        # provider response that produced it.
        outcome = validate_records(
            Rating,
            [candidate(source, ingested_at, value="bad")],
            provider_id="understat",
            dataset=DatasetType.TEAM_RATING,
            quarantined_at=QUARANTINED_AT,
            source_content_hash="a" * 64,
        )

        assert outcome.quarantined[0].source_content_hash == "a" * 64


class TestReasonClassification:
    def test_an_absent_required_field_is_a_missing_field(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The signature of upstream schema drift — a renamed or removed
        # column — and the most urgent reason to surface, because it means an
        # adapter needs maintenance rather than that one row was bad.
        broken = candidate(source, ingested_at)
        del broken["team"]

        outcome = validate([broken])

        assert outcome.quarantined[0].reason is QuarantineReason.MISSING_FIELD

    def test_a_value_outside_its_range_is_out_of_range(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        outcome = validate_records(
            MatchResult,
            [
                {
                    "fixture_id": "fixture-000000000000000000000000",
                    "kickoff_utc": ingested_at,
                    "full_time": {"home": -1, "away": 0},
                    "status": MatchStatus.FINISHED,
                    "ingested_at": ingested_at,
                    "sources": (source,),
                }
            ],
            provider_id="football_data_co_uk",
            dataset=DatasetType.MATCH_RESULTS,
            quarantined_at=QUARANTINED_AT,
        )

        assert outcome.quarantined[0].reason is QuarantineReason.OUT_OF_RANGE

    def test_a_self_contradictory_record_is_an_invalid_value(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Each field is individually plausible; the record contradicts itself.
        outcome = validate_records(
            MatchResult,
            [
                {
                    "fixture_id": "fixture-000000000000000000000000",
                    "kickoff_utc": ingested_at,
                    "full_time": Score(home=1, away=1),
                    "half_time": Score(home=2, away=0),
                    "status": MatchStatus.FINISHED,
                    "ingested_at": ingested_at,
                    "sources": (source,),
                }
            ],
            provider_id="football_data_co_uk",
            dataset=DatasetType.MATCH_RESULTS,
            quarantined_at=QUARANTINED_AT,
        )

        assert outcome.quarantined[0].reason is QuarantineReason.INVALID_VALUE

    def test_a_naive_timestamp_is_caught_at_the_boundary(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # A provider reporting local time must not slip through: every
        # point-in-time cutoff derived from it would be silently wrong.
        naive = candidate(source, ingested_at)
        naive["ingested_at"] = datetime(2026, 8, 2, 12, 0)

        outcome = validate([naive])

        assert len(outcome.quarantined) == 1


class TestDuplicateDetection:
    def test_an_identical_repeat_is_absorbed(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Matches the repository's own write contract: deterministic canonical
        # IDs exist to make re-ingesting the same fact free.
        outcome = validate([candidate(source, ingested_at), candidate(source, ingested_at)])

        assert len(outcome.accepted) == 1
        assert outcome.quarantined == ()

    def test_a_repeat_with_different_provenance_but_the_same_fact_is_absorbed(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # A row appearing twice in one payload with an identical fact but a
        # different per-row fetch timestamp is not the provider contradicting
        # itself -- it is the same shape of routine re-observation
        # RecordRepository.add_all absorbs across batches, just within one.
        # Comparing every field, including provenance, would misclassify it
        # as DUPLICATE_IN_BATCH.
        later = SourceRef(
            provider_id=source.provider_id,
            provider_native_id=source.provider_native_id,
            retrieved_at=ingested_at + timedelta(days=1),
        )
        outcome = validate(
            [
                candidate(source, ingested_at, value=1800.0),
                candidate(later, ingested_at + timedelta(days=1), value=1800.0),
            ]
        )

        assert len(outcome.accepted) == 1
        assert outcome.quarantined == ()

    def test_a_contradictory_duplicate_is_quarantined(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The provider contradicted itself inside one payload. Caught here
        # rather than at the repository, where it would surface as a write
        # conflict with no provider attribution and the batch half-written.
        outcome = validate(
            [
                candidate(source, ingested_at, value=1800.0),
                candidate(source, ingested_at, value=1900.0),
            ]
        )

        assert len(outcome.accepted) == 1
        assert outcome.accepted[0].value == 1800.0
        assert outcome.quarantined[0].reason is QuarantineReason.DUPLICATE_IN_BATCH

    def test_different_entities_are_not_duplicates(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        outcome = validate(
            [
                candidate(source, ingested_at, team="Arsenal"),
                candidate(source, ingested_at, team="Chelsea"),
            ]
        )

        assert len(outcome.accepted) == 2


class TestReporting:
    def test_rejection_rate_is_the_number_worth_alerting_on(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # An absolute count is not comparable across providers of different
        # sizes; a rate moving from 0.1% to 4% is a signal regardless of
        # volume.
        outcome = validate(
            [
                candidate(source, ingested_at, team="Arsenal"),
                candidate(source, ingested_at, team="Chelsea"),
                candidate(source, ingested_at, team="Liverpool", value="bad"),
                candidate(source, ingested_at, team="Everton", value="bad"),
            ]
        )

        assert outcome.total == 4
        assert outcome.rejection_rate == 0.5

    def test_outcomes_combine_for_run_level_reporting(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # A daily refresh validates many batches; the run's overall rate is
        # what gets logged and alerted on.
        first = validate([candidate(source, ingested_at, team="Arsenal")])
        second = validate([candidate(source, ingested_at, team="Chelsea", value="bad")])

        combined = summarise([first, second])

        assert combined.total == 2
        assert combined.rejection_rate == 0.5


class TestDeterminism:
    def test_validating_a_batch_twice_produces_identical_output(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Bronze replay must be deterministic, which is why the quarantine
        # timestamp is passed in rather than read from the clock.
        batch = [candidate(source, ingested_at, value="bad")]

        assert validate(batch) == validate(batch)

    def test_the_quarantine_timestamp_is_the_one_supplied(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        supplied = QUARANTINED_AT + timedelta(days=1)

        outcome = validate_records(
            Rating,
            [candidate(source, ingested_at, value="bad")],
            provider_id="x",
            dataset=DatasetType.TEAM_RATING,
            quarantined_at=supplied,
        )

        assert outcome.quarantined[0].quarantined_at == supplied


class TestQuarantineRecordsAreImmutable:
    def test_a_quarantined_record_cannot_be_edited(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        outcome = validate([candidate(source, ingested_at, value="bad")])

        with pytest.raises(Exception, match="frozen"):
            outcome.quarantined[0].reason = QuarantineReason.MISSING_FIELD  # type: ignore[misc]

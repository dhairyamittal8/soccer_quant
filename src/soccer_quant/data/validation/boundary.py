"""Boundary validation: what enters Silver, and what is set aside with a reason.

The rule from docs/ARCHITECTURE.md §5.3 is that invalid data is rejected at the
adapter boundary rather than silently coerced. §5.3.1 adds the harder half:
rejected does not mean discarded.

Dropping bad rows is the tempting implementation and the damaging one. A
provider changes a column name, the parser starts producing rows that fail
validation, they vanish, and the pipeline keeps reporting success. Row counts
sag by a few percent a week, nobody is looking at row counts, and the drift
surfaces months later as a model trained on a quietly truncated dataset.
Quarantine turns that silence into a number: rejections are counted, attributed
to a provider and a reason, and are therefore alertable.

Validation failures are values here, not exceptions. A provider serving a
malformed row is expected, recurring, and countable — not exceptional. Raising
would force every caller into a `try` block whose only sensible action is to
carry on, and would abort a batch of ten thousand good rows because one was
bad. `validate_records` therefore never raises for bad data; it partitions.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.providers.ports import CandidateRecord, DatasetType
from soccer_quant.data.schemas.envelope import CanonicalRecord


class QuarantineReason(StrEnum):
    """Why a candidate record did not reach Silver.

    Coarse on purpose. These exist for triage — "is this provider drifting its
    schema, or serving bad values?" — and a taxonomy fine enough to distinguish
    every pydantic error type would be one nobody reads. The precise error is
    preserved in `QuarantinedRecord.detail`; the reason is what an alert
    groups by.
    """

    MISSING_FIELD = "missing_field"
    """A required field was absent.

    The signature of upstream schema drift: a renamed or removed column. The
    most urgent reason to see, because it usually means an adapter needs
    maintenance rather than that one row was bad.
    """

    OUT_OF_RANGE = "out_of_range"
    """A value was present but outside what the field permits.

    Usually a unit or parsing error — a percentage expressed as a fraction, a
    decimal comma, a fractional price read as decimal odds.
    """

    INVALID_VALUE = "invalid_value"
    """A value was present and in range but failed a semantic rule.

    A team playing itself, a half-time score exceeding full time — cases where
    each field is individually plausible but the record contradicts itself.
    """

    DUPLICATE_IN_BATCH = "duplicate_in_batch"
    """Another candidate in the same batch claimed this identity with
    different contents.

    Caught here rather than at the repository, where it would surface as an
    ImmutabilityError deep in a write path with no provider attribution and
    the batch already half-written.
    """


class QuarantinedRecord(BaseModel):
    """A candidate that failed validation, kept with enough context to act on.

    Retains the original candidate rather than just an error message: the
    common response to a spike in quarantine is to fix the adapter and
    reprocess, and that is only possible if what the adapter produced was
    kept.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_id: str = Field(min_length=1)
    dataset: DatasetType
    reason: QuarantineReason
    detail: str
    """The underlying validation error, verbatim. What a human reads when the
    reason code is not enough to explain what went wrong."""

    candidate: dict[str, Any]
    """The record as the adapter produced it.

    Untyped by nature — that is what makes it quarantine rather than data.
    """

    source_content_hash: str | None = None
    """The Bronze payload this candidate came from.

    Optional only because a caller may validate records not sourced from a
    stored payload (a fixture in a test, a backfill). When present it closes
    the loop: a quarantined record leads back to the exact provider response
    that produced it.
    """

    quarantined_at: UtcDatetime


class ValidationOutcome[RecordT: CanonicalRecord](BaseModel):
    """The result of validating a batch: what passed, and what did not.

    Both halves are returned together because reporting only the accepted
    records is how quarantine silently becomes discarding — a caller that
    receives just the good rows has no way to know any were lost, which is the
    exact failure this design exists to prevent.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    accepted: tuple[RecordT, ...] = ()
    quarantined: tuple[QuarantinedRecord, ...] = ()

    @property
    def total(self) -> int:
        """How many candidates were considered."""
        return len(self.accepted) + len(self.quarantined)

    @property
    def rejection_rate(self) -> float:
        """Fraction of candidates quarantined, in [0, 1]; 0.0 for an empty batch.

        The number worth alerting on. An absolute count is not comparable
        across providers of different sizes, whereas a rate that moves from
        0.1% to 4% is a signal regardless of volume.
        """
        if self.total == 0:
            return 0.0
        return len(self.quarantined) / self.total


def _reason_for(error: ValidationError) -> QuarantineReason:
    """Classify a pydantic error into a triage category.

    Uses the first reported error: a record with several problems is usually
    suffering from one cause, and reporting each separately would multiply
    alert volume without adding information. The full error text is preserved
    on the quarantined record regardless.
    """
    first = error.errors()[0]
    error_type = str(first.get("type", ""))
    if error_type == "missing":
        return QuarantineReason.MISSING_FIELD
    if error_type.startswith(("greater_than", "less_than", "too_short", "too_long")):
        return QuarantineReason.OUT_OF_RANGE
    return QuarantineReason.INVALID_VALUE


def validate_records[
    RecordT: CanonicalRecord
](
    record_type: type[RecordT],
    candidates: Iterable[CandidateRecord],
    *,
    provider_id: str,
    dataset: DatasetType,
    quarantined_at: UtcDatetime,
    source_content_hash: str | None = None,
) -> ValidationOutcome[RecordT]:
    """Partition candidates into validated records and quarantined failures.

    Never raises for bad data. A malformed candidate is a value in the
    returned outcome, not an exception — see the module docstring for why.

    Args:
        record_type: The canonical schema to validate against.
        candidates: Records in canonical shape, as produced by an adapter's
            `parse`.
        provider_id: Attribution for any quarantined records.
        dataset: Which dataset these candidates belong to.
        quarantined_at: Timestamp recorded on quarantined records. Passed in
            rather than read from the clock so that validating the same batch
            twice produces identical output, which keeps Bronze replay
            deterministic.
        source_content_hash: The Bronze payload behind these candidates, if
            there is one.

    Returns:
        Both the accepted records and the quarantined failures.

    Duplicates within the batch are detected here rather than left to the
    repository. Two candidates deriving the same canonical ID with
    substantively different contents means the provider contradicted itself
    inside one payload; the first is kept and later ones are quarantined, so
    the conflict is visible and attributed instead of surfacing later as a
    write conflict with no provider context. A repeat that agrees on
    everything but its provenance (`CanonicalRecord.content_equals`) is not a
    conflict and is absorbed, matching the repository's own write contract —
    a row appearing twice with an identical fact but a different per-row
    fetch timestamp is not the provider contradicting itself.
    """
    accepted: list[RecordT] = []
    quarantined: list[QuarantinedRecord] = []
    seen: dict[CanonicalId, RecordT] = {}

    def reject(candidate: CandidateRecord, reason: QuarantineReason, detail: str) -> None:
        quarantined.append(
            QuarantinedRecord(
                provider_id=provider_id,
                dataset=dataset,
                reason=reason,
                detail=detail,
                candidate=dict(candidate),
                source_content_hash=source_content_hash,
                quarantined_at=quarantined_at,
            )
        )

    for candidate in candidates:
        try:
            record = record_type.model_validate(candidate)
        except ValidationError as error:
            reject(candidate, _reason_for(error), str(error))
            continue

        previous = seen.get(record.canonical_id)
        if previous is not None:
            if not previous.content_equals(record):
                reject(
                    candidate,
                    QuarantineReason.DUPLICATE_IN_BATCH,
                    f"{record.canonical_id} already appeared in this batch with "
                    "different contents",
                )
            continue

        seen[record.canonical_id] = record
        accepted.append(record)

    return ValidationOutcome[RecordT](
        accepted=tuple(accepted),
        quarantined=tuple(quarantined),
    )


def summarise(outcomes: Sequence[ValidationOutcome[Any]]) -> ValidationOutcome[Any]:
    """Combine per-batch outcomes into one, for run-level reporting.

    A daily refresh validates many batches across many providers, and the
    quantity worth logging and alerting on is the run's overall rejection
    rate, not each batch's.
    """
    return ValidationOutcome[Any](
        accepted=tuple(record for outcome in outcomes for record in outcome.accepted),
        quarantined=tuple(record for outcome in outcomes for record in outcome.quarantined),
    )

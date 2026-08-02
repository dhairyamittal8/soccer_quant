"""The provenance envelope every canonical record carries.

Three properties come from this module, and each one is load-bearing for a
guarantee stated in docs/ARCHITECTURE.md §2.

**Provenance.** Every record records which provider(s) contributed to it and
when each was retrieved. Without this, the question "why does our xG for this
match differ from the one on the website" is unanswerable, and multi-source
merge (`DATA_LAYER_DESIGN.md` §7) has nothing to merge *on*.

**Bitemporality.** `ingested_at` — when we learned a fact — is separate from
the fact's own event time. Point-in-time correctness depends entirely on the
first: a feature computed as of time `T` may use only records with
`ingested_at <= T`, regardless of when the underlying event happened. An
injury that occurred on Tuesday but was published on Thursday was not knowable
on Wednesday, and a naive join on event time would leak it into Wednesday's
features. That leak inflates backtest results and is invisible until real
money is lost, which is why the distinction is structural here rather than a
convention (§5.4).

**Identity that cannot disagree with its data.** `canonical_id` is derived
from the record's natural key rather than supplied by the caller, so a record
whose ID does not match its contents cannot be constructed. See
`CanonicalRecord` below.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from soccer_quant.core.identifiers import (
    CanonicalId,
    EntityType,
    NaturalKeyPart,
    derive_canonical_id,
)
from soccer_quant.core.types import Confidence, UtcDatetime


class SourceRef(BaseModel):
    """One provider's contribution to a canonical record.

    Kept as a list on every record rather than a single "source" field
    because reconciliation across providers is a first-class pipeline stage,
    not an afterthought: a Gold record for a match may take its score from one
    provider and its xG from another, and both must remain attributable.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_id: str = Field(min_length=1)
    provider_native_id: str = Field(min_length=1)
    """The provider's own identifier for this entity.

    Retained even though it is never used as a join key, because it is what
    makes a discrepancy investigable — it is the value to paste back into the
    provider's own interface when our number and theirs disagree.
    """

    provider_native_name: str | None = None
    """The provider's own name for the entity, before normalization.

    Kept for the crosswalk's benefit: when a fuzzy match is reviewed, the
    reviewer needs to see what the provider actually said, not what our
    normalizer reduced it to.
    """

    retrieved_at: UtcDatetime
    confidence: Confidence = 1.0
    """How much this provider's contribution is trusted, in [0, 1].

    Below 1.0 when entity resolution was fuzzy rather than exact. Records
    resolved below the review threshold still reach Gold, flagged rather than
    dropped, so that a stalled review queue degrades quality visibly instead
    of silently starving models of rows.
    """


class CanonicalRecord(BaseModel, ABC):
    """Base for every canonical entity: envelope, identity, and provenance.

    Subclasses declare `entity_type` and implement `natural_key`. Everything
    else — the identifier, its verification, and the envelope — is handled
    here, so no entity can accidentally opt out of it.

    Frozen, because immutability is what the audit and reproducibility story
    rests on (§2). Corrections arrive as new records with a higher
    `record_version`, never as edits, so history stays reconstructable.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entity_type: ClassVar[EntityType]
    """The entity's namespace, used to derive and prefix its canonical ID.

    A `ClassVar` rather than a field: it is a property of the *type*, and
    making it a field would allow a Team record claiming to be a Venue.
    """

    canonical_id: CanonicalId = CanonicalId("")
    """Deterministic identifier, derived from `natural_key()`.

    Defaulted rather than required so callers do not have to compute it —
    they cannot get it wrong, and they cannot forget. Supplying it explicitly
    is allowed (deserialization does), but a supplied value that disagrees
    with the record's own natural key is rejected. See `_verify_canonical_id`.
    """

    record_version: int = Field(default=1, ge=1)
    """Increments when a correction supersedes an earlier version of this record.

    Corrections are new rows, never destructive updates, which is what makes
    "what did we believe as of date X" answerable — for point-in-time backtest
    correctness and for explaining what a model actually saw.
    """

    ingested_at: UtcDatetime
    """When this system learned the fact. The field point-in-time logic uses.

    Not "when the fact happened" — see the module docstring. This is the only
    timestamp that answers "what did we know, and when," and it is the one the
    feature store filters on.
    """

    sources: tuple[SourceRef, ...] = Field(min_length=1)
    """Every provider that contributed to this record, in no significant order.

    At least one: a canonical record with no provenance cannot be audited,
    reconciled, or explained, and its presence in the store would be
    unaccountable.
    """

    as_of: date | None = None
    """The date this record's values were current, for slowly-changing entities.

    Set on entities modelled as time series of states rather than events —
    Elo ratings, market values. `None` for entities whose facts do not have a
    validity date.
    """

    @abstractmethod
    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        """The fields that identify this entity, in a fixed order.

        Order is part of the contract: reordering the returned tuple changes
        every derived identifier for the entity type, which in a persisted
        store means every existing row is orphaned. Treat a change here as a
        migration, not a refactor.
        """

    def content_equals(self, other: CanonicalRecord) -> bool:
        """Whether two records describe the same fact, ignoring provenance.

        `sources[].retrieved_at` and `ingested_at` legitimately differ on
        every re-fetch, even when nothing about the fact itself changed —
        the normal shape of a `FULL_SNAPSHOT` provider re-publishing an
        unchanged row (`DATA_LAYER_DESIGN.md` §8). Comparing every field, as
        `==` does, would treat that routine re-fetch as a conflict and
        defeat the reason canonical IDs are deterministic in the first
        place: that re-ingesting the same fact is a no-op. This is the
        equality a write-conflict check should use instead of `==` — see
        `RecordRepository.add_all` and `validate_records`, both of which use
        it for exactly that reason.

        A difference in `canonical_id` is checked first and short-circuits
        the rest: two records that do not even claim to be the same entity
        are never content-equal, regardless of what else matches.
        """
        if self.canonical_id != other.canonical_id:
            return False
        excluded = {"ingested_at", "sources"}
        return self.model_dump(exclude=excluded) == other.model_dump(exclude=excluded)

    @model_validator(mode="after")
    def _verify_canonical_id(self) -> Self:
        """Derive the identifier, or verify a supplied one against the data.

        Deriving on construction makes it impossible to store a record whose
        ID does not describe its contents. Verifying a supplied one makes
        deserialization round-trip safely while still catching a record whose
        identity and payload have drifted apart — which, given that the ID is
        what every downstream join uses, would otherwise be a corruption that
        propagates silently through features and into predictions.
        """
        expected = derive_canonical_id(self.entity_type, *self.natural_key())
        if not self.canonical_id:
            # `object.__setattr__` rather than plain assignment because the
            # model is frozen. This is the documented way to populate a field
            # from an after-validator on a frozen model: returning a copy is
            # not supported when validating via `__init__`, and unfreezing the
            # model to allow assignment would give up the immutability the
            # audit trail depends on for the sake of one line here.
            object.__setattr__(self, "canonical_id", expected)
            return self
        if self.canonical_id != expected:
            raise ValueError(
                f"canonical_id does not match natural key: "
                f"got {self.canonical_id!r}, natural key derives {expected!r}"
            )
        return self


class TemporalRecord(CanonicalRecord, ABC):
    """A canonical record describing something that happened at a point in time.

    Separate from `CanonicalRecord` because not every entity is an event.
    Reference entities — a competition, a team, a venue — have no meaningful
    event time, and giving them a synthetic one (their creation date? the date
    we first saw them?) would invite exactly the mistake this hierarchy exists
    to prevent: joining on event time and calling the result point-in-time
    correct.

    Only the entities that genuinely have an event time carry one, and they
    expose it uniformly so that point-in-time logic never needs to know which
    entity it is holding — the field filling the role differs per entity
    (`Fixture.kickoff_utc`, `OddsQuote.observed_at`, `TeamRating.as_of`), the
    accessor does not.
    """

    @property
    @abstractmethod
    def event_time(self) -> UtcDatetime:
        """When this fact became true in the world.

        Never the field to filter on for point-in-time correctness — that is
        always `ingested_at`. This exists for ordering a time series, for
        partitioning, and for describing the fact, not for deciding what was
        knowable when.
        """

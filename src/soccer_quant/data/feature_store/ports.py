"""The feature store's retrieval contract, and the primitive that makes its
point-in-time guarantee structural rather than conventional.

docs/ARCHITECTURE.md §5.6 states the retrieval contract conceptually as
`get_features(entity_ids, as_of: datetime) -> FeatureFrame`, and names the
feature store as "the sole enforcement point for the bitemporal rule in
§5.4." `PointInTimeView` is what makes that enforcement real rather than
aspirational: it is the *only* way this package reads a Silver
`RecordRepository`, and every read it exposes is already bound to one
`as_of` cutoff. A feature transform given a `PointInTimeView` has no method
to call that would return a record `ingested_at` after that cutoff — the
lookahead §8.1 warns about is not filtered out after the fact here, it has
no expression in the type at all.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.schemas.envelope import CanonicalRecord
from soccer_quant.data.storage.ports import RecordRepository

type FeatureValue = float | int | str | bool | None
"""What one feature may hold for one entity.

Narrower than `Any`: a feature store exists to produce model inputs, and
every admissible type here is one a model can consume directly with no
further coercion. `float` covers the overwhelming majority of real features
(rates, counts-as-rates, days); `int`, `str`, and `bool` are kept for
counts, categorical features, and flags. `None` is a feature that could not
be computed for this entity as of this cutoff — insufficient history, most
commonly — which is a normal outcome a model's own missing-value handling
must see, not an error this layer should hide.
"""


class FeatureRow(BaseModel):
    """One entity's feature values, as of one cutoff."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entity_id: CanonicalId
    values: Mapping[str, FeatureValue]


class FeatureFrame(BaseModel):
    """The result of one `get_features` call.

    Named and versioned as a whole, not per-row: every row in one frame was
    produced by the same feature set at the same cutoff, which is what
    makes "a model trained on `features_v3`" (§5.6) a claim about the whole
    frame rather than something that has to be checked row by row.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature_set: str = Field(min_length=1)
    feature_set_version: str = Field(min_length=1)
    as_of: UtcDatetime
    rows: tuple[FeatureRow, ...] = ()

    def get(self, entity_id: CanonicalId) -> FeatureRow | None:
        """This frame's row for one entity, or `None` if it has none.

        `None` here is a different absence than a `FeatureValue` of `None`:
        this is "this entity was not part of the request or had no
        computable row at all," not "this one feature could not be
        computed for an entity that otherwise has a row."
        """
        for row in self.rows:
            if row.entity_id == entity_id:
                return row
        return None


@runtime_checkable
class FeatureStore(Protocol):
    """The feature store's retrieval contract (§5.6).

    One method, deliberately: every other capability a feature store needs
    — registering definitions, publishing snapshots, choosing a storage
    backend — is a concern of *building* a `FeatureFrame`, not of serving
    one, and belongs on a separate interface so a caller that only ever
    reads features (a live pricing job, a backtest) depends on nothing it
    does not use.
    """

    def get_features(self, entity_ids: Sequence[CanonicalId], as_of: UtcDatetime) -> FeatureFrame:
        """Every registered feature, for these entities, as known at `as_of`.

        Args:
            entity_ids: Which entities to compute features for. An entity
                with no row in the returned frame had nothing computable —
                not an error, since a fixture early in its history may have
                no prior meetings to compute recent form from.
            as_of: The point-in-time cutoff. Per §5.4, this bounds
                `ingested_at`, not `event_time`: a feature computed as of
                `T` may use only facts this system knew by `T`, regardless
                of when those facts happened in the world.

        Returns:
            One `FeatureFrame` covering every entity that had at least one
            computable feature.
        """


class PointInTimeView[RecordT: CanonicalRecord]:
    """A read-only, `as_of`-bound view over one Silver `RecordRepository`.

    The only way feature-computation code may read Silver. Handing a
    transform the repository directly would let a bug call `get()` or
    `iter_records()` with no cutoff, or with the wrong one — this exists so
    that mistake has no method to make: every read below is already bound
    to the `as_of` this view was built with.
    """

    def __init__(self, records: RecordRepository[RecordT], as_of: UtcDatetime) -> None:
        self._records = records
        self._as_of = as_of

    @property
    def as_of(self) -> UtcDatetime:
        return self._as_of

    def get(self, canonical_id: CanonicalId) -> RecordT | None:
        """As `RecordRepository.get`, permanently bound to this view's `as_of`."""
        return self._records.get(canonical_id, known_at=self._as_of)

    def require(self, canonical_id: CanonicalId) -> RecordT:
        """As `RecordRepository.require`, permanently bound to this view's `as_of`."""
        return self._records.require(canonical_id, known_at=self._as_of)

    def iter_records(self) -> Iterator[RecordT]:
        """As `RecordRepository.iter_records`, permanently bound to this view's `as_of`."""
        return self._records.iter_records(known_at=self._as_of)

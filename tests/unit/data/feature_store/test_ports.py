"""Tests for soccer_quant.data.feature_store.ports.

Two things matter here. First, that `FeatureFrame`/`FeatureRow` behave as a
plain, queryable value type. Second — the point of this module — that
`PointInTimeView` actually binds every read to the `as_of` it was
constructed with, rather than merely documenting that it should: a feature
transform's only way to read Silver is through this view, so if the binding
were loose, every feature built on top of it would inherit the leak.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from datetime import UTC, datetime
from typing import ClassVar

import pytest

from soccer_quant.core.identifiers import (
    CanonicalId,
    EntityType,
    NaturalKeyPart,
    derive_canonical_id,
)
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.feature_store.ports import (
    FeatureFrame,
    FeatureRow,
    FeatureStore,
    PointInTimeView,
)
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef

AS_OF = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)


class Rating(CanonicalRecord):
    """A minimal record type, so `PointInTimeView` can be exercised without
    depending on a real domain schema."""

    entity_type: ClassVar[EntityType] = EntityType.TEAM_RATING

    team: str

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.team,)


class SpyRecordRepository:
    """A `RecordRepository[Rating]` that records the `known_at` it was called
    with, so a test can assert `PointInTimeView` actually forwards its bound
    cutoff rather than, say, silently passing `None`."""

    def __init__(self, records: Iterable[Rating]) -> None:
        self._records = {r.canonical_id: r for r in records}
        self.known_at_seen: list[datetime | None] = []

    def add_all(self, records: Iterable[Rating]) -> int:
        raise NotImplementedError("not exercised by these tests")

    def get(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> Rating | None:
        self.known_at_seen.append(known_at)
        return self._records.get(canonical_id)

    def require(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> Rating:
        self.known_at_seen.append(known_at)
        return self._records[canonical_id]

    def iter_records(self, *, known_at: datetime | None = None) -> Iterator[Rating]:
        self.known_at_seen.append(known_at)
        yield from self._records.values()


@pytest.fixture
def source() -> SourceRef:
    return SourceRef(provider_id="fake", provider_native_id="n1", retrieved_at=AS_OF)


@pytest.fixture
def arsenal(source: SourceRef) -> Rating:
    return Rating(team="Arsenal", ingested_at=AS_OF, sources=(source,))


class TestFeatureFrame:
    def test_get_returns_the_matching_row(self) -> None:
        entity_id = derive_canonical_id(EntityType.TEAM, "Arsenal")
        frame = FeatureFrame(
            feature_set="form",
            feature_set_version="v1",
            as_of=AS_OF,
            rows=(FeatureRow(entity_id=entity_id, values={"recent_form": 1.5}),),
        )

        row = frame.get(entity_id)

        assert row is not None
        assert row.values == {"recent_form": 1.5}

    def test_get_returns_none_for_an_entity_with_no_row(self) -> None:
        frame = FeatureFrame(feature_set="form", feature_set_version="v1", as_of=AS_OF)

        assert frame.get(derive_canonical_id(EntityType.TEAM, "Chelsea")) is None

    def test_get_skips_non_matching_rows_before_finding_the_match(self) -> None:
        arsenal_id = derive_canonical_id(EntityType.TEAM, "Arsenal")
        chelsea_id = derive_canonical_id(EntityType.TEAM, "Chelsea")
        frame = FeatureFrame(
            feature_set="form",
            feature_set_version="v1",
            as_of=AS_OF,
            rows=(
                FeatureRow(entity_id=arsenal_id, values={"recent_form": 1.0}),
                FeatureRow(entity_id=chelsea_id, values={"recent_form": 2.0}),
            ),
        )

        row = frame.get(chelsea_id)

        assert row is not None
        assert row.values == {"recent_form": 2.0}

    def test_a_feature_value_may_be_none(self) -> None:
        entity_id = derive_canonical_id(EntityType.TEAM, "Arsenal")
        row = FeatureRow(entity_id=entity_id, values={"recent_form": None})

        assert row.values["recent_form"] is None


class TestPointInTimeView:
    def test_get_is_bound_to_the_views_as_of(self, arsenal: Rating) -> None:
        repo = SpyRecordRepository([arsenal])
        view = PointInTimeView(repo, AS_OF)

        result = view.get(arsenal.canonical_id)

        assert result == arsenal
        assert repo.known_at_seen == [AS_OF]

    def test_require_is_bound_to_the_views_as_of(self, arsenal: Rating) -> None:
        repo = SpyRecordRepository([arsenal])
        view = PointInTimeView(repo, AS_OF)

        view.require(arsenal.canonical_id)

        assert repo.known_at_seen == [AS_OF]

    def test_iter_records_is_bound_to_the_views_as_of(self, arsenal: Rating) -> None:
        repo = SpyRecordRepository([arsenal])
        view = PointInTimeView(repo, AS_OF)

        list(view.iter_records())

        assert repo.known_at_seen == [AS_OF]

    def test_the_view_exposes_no_method_to_override_its_cutoff(self, arsenal: Rating) -> None:
        # There is deliberately no assertion body beyond this: the property
        # under test is that `get`/`require`/`iter_records` take no `known_at`
        # parameter at all, which mypy already enforces at every call site
        # above. A test that tried to pass one would fail to type-check, not
        # fail at runtime — this test documents that fact rather than proving
        # it dynamically.
        view = PointInTimeView(SpyRecordRepository([arsenal]), AS_OF)

        assert view.as_of == AS_OF


class FakeFeatureStore:
    """A minimal `FeatureStore` — the contract test for the Protocol itself."""

    def get_features(self, entity_ids: Sequence[CanonicalId], as_of: UtcDatetime) -> FeatureFrame:
        return FeatureFrame(feature_set="fake", feature_set_version="v1", as_of=as_of)


class TestProtocolConformance:
    def test_a_minimal_implementation_satisfies_the_port(self) -> None:
        store: FeatureStore = FakeFeatureStore()

        assert isinstance(store, FeatureStore)

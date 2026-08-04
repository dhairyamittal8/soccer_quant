"""Shared fixtures for the models.gbm test suite: an in-memory
`RecordRepository` fake, `Fixture`/`MatchResult` builders, and a
`FeatureStore` fake -- what every `dataset.build_training_frame` test
needs, and what later M9 commits (LightGBM training, evaluation) are
expected to need again against the same pipeline's output.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import datetime

import pytest

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.types import MatchStatus, Score, UtcDatetime
from soccer_quant.data.feature_store.ports import FeatureFrame, FeatureRow, FeatureValue
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.storage.ports import RecordRepository

PROVIDER_ID = "fake_provider"
COMPETITION_ID = derive_canonical_id(EntityType.COMPETITION, "Test League", "TST")
SEASON_ID = derive_canonical_id(EntityType.SEASON, COMPETITION_ID, "2025-2026")


class InMemoryRecordRepository[RecordT: CanonicalRecord]:
    """A minimal `RecordRepository[RecordT]` fake, matching the same shape
    every other test suite in this repository defines locally."""

    def __init__(self) -> None:
        self._records: list[RecordT] = []

    def add_all(self, records: Iterable[RecordT]) -> int:
        added = list(records)
        self._records.extend(added)
        return len(added)

    def get(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT | None:
        candidates = [
            r
            for r in self._records
            if r.canonical_id == canonical_id and (known_at is None or r.ingested_at <= known_at)
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda r: (r.record_version, r.ingested_at))

    def require(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT:
        record = self.get(canonical_id, known_at=known_at)
        assert record is not None
        return record

    def iter_records(self, *, known_at: datetime | None = None) -> Iterator[RecordT]:
        seen: set[CanonicalId] = set()
        for record in sorted(self._records, key=lambda r: r.ingested_at, reverse=True):
            if known_at is not None and record.ingested_at > known_at:
                continue
            if record.canonical_id in seen:
                continue
            seen.add(record.canonical_id)
            yield record


class FakeFeatureStore:
    """A `FeatureStore` fake serving a fixed `{entity_id: values}` mapping,
    regardless of `as_of` -- point-in-time correctness for the sources
    `build_training_frame` reads is each real `FeatureStore`'s own
    responsibility (§5.6), already proven by the feature-set test suites
    that exercise it; this fake exists only to prove `build_training_frame`
    itself assembles what a store returns correctly, so it does not need to
    re-simulate the cutoff.

    `calls` records every `get_features` invocation's `entity_ids`, so a
    test can assert a store was queried exactly once even though a team
    may appear as both a fixture's home and away side across several
    fixtures in one frame.
    """

    def __init__(
        self,
        feature_set: str,
        feature_set_version: str,
        rows: Mapping[CanonicalId, Mapping[str, FeatureValue]],
    ) -> None:
        self._feature_set = feature_set
        self._feature_set_version = feature_set_version
        self._rows = rows
        self.calls: list[tuple[CanonicalId, ...]] = []

    def get_features(self, entity_ids: Iterable[CanonicalId], as_of: UtcDatetime) -> FeatureFrame:
        entity_ids = tuple(entity_ids)
        self.calls.append(entity_ids)
        rows = tuple(
            FeatureRow(entity_id=entity_id, values=self._rows[entity_id])
            for entity_id in entity_ids
            if entity_id in self._rows
        )
        return FeatureFrame(
            feature_set=self._feature_set,
            feature_set_version=self._feature_set_version,
            as_of=as_of,
            rows=rows,
        )


@pytest.fixture
def make_feature_store() -> type[FakeFeatureStore]:
    """The `FakeFeatureStore` class itself, exposed as a fixture per this
    suite's own convention (test directories have no `__init__.py`, so a
    test module cannot import a sibling `conftest.py` by dotted path --
    see `tests/conftest.py`'s own docstring)."""
    return FakeFeatureStore


@pytest.fixture
def fixtures() -> RecordRepository[Fixture]:
    return InMemoryRecordRepository[Fixture]()


@pytest.fixture
def results() -> RecordRepository[MatchResult]:
    return InMemoryRecordRepository[MatchResult]()


def _team_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.TEAM, name)


@pytest.fixture
def team_id() -> Callable[[str], CanonicalId]:
    return _team_id


@pytest.fixture
def make_fixture() -> Callable[..., Fixture]:
    def _make(
        home: str,
        away: str,
        kickoff_utc: datetime,
        *,
        ingested_at: datetime | None = None,
        status: MatchStatus = MatchStatus.FINISHED,
    ) -> Fixture:
        return Fixture(
            competition_id=COMPETITION_ID,
            season_id=SEASON_ID,
            home_team_id=_team_id(home),
            away_team_id=_team_id(away),
            kickoff_utc=kickoff_utc,
            status=status,
            ingested_at=ingested_at or kickoff_utc,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=f"{home}-{away}-{kickoff_utc.date()}",
                    retrieved_at=ingested_at or kickoff_utc,
                ),
            ),
        )

    return _make


@pytest.fixture
def make_result() -> Callable[..., MatchResult]:
    def _make(
        fixture: Fixture,
        home_goals: int,
        away_goals: int,
        *,
        ingested_at: datetime | None = None,
        status: MatchStatus = MatchStatus.FINISHED,
    ) -> MatchResult:
        when = ingested_at or fixture.kickoff_utc
        return MatchResult(
            fixture_id=fixture.canonical_id,
            kickoff_utc=fixture.kickoff_utc,
            full_time=Score(home=home_goals, away=away_goals),
            status=status,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=str(fixture.canonical_id),
                    retrieved_at=when,
                ),
            ),
        )

    return _make

"""Shared fixtures for pricing integration tests.

`clv.py` (M11 commit 3) and `settlement.py` (M11 commit 4) both prove
composition against a real `Fixture`/`MatchResult` pair held in a minimal
`RecordRepository` fake -- `test_clv_integration.py` and
`test_settlement_integration.py` each grew an identical copy of both. This
is that fake and that fixture, consolidated once for this directory, the
same move M7's own completion commit made for a `FeatureDefinitionRepository`
fake duplicated across six files. `expected_value.py`'s own integration
test needs neither: it is a pure function with no repository dependency.

Per `tests/conftest.py`'s own rule, this stays local to the suite that
tests it rather than moving to the root conftest.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime, timedelta

import pytest

from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository

PREDICTION_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
KICKOFF = datetime(2026, 1, 1, 15, 0, tzinfo=UTC)

_COMPETITION_ID = derive_canonical_id(EntityType.COMPETITION, "Premier League", "ENG")
_SEASON_ID = derive_canonical_id(EntityType.SEASON, _COMPETITION_ID, "2025-2026")
_HOME_TEAM = derive_canonical_id(EntityType.TEAM, "Arsenal", "ENG")
_AWAY_TEAM = derive_canonical_id(EntityType.TEAM, "Chelsea", "ENG")


class InMemoryRecordRepository[RecordT: CanonicalRecord]:
    """A minimal RecordRepository fake for integration tests."""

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
        if record is None:
            raise RecordNotFoundError(f"no record known for {canonical_id!r} as of {known_at!r}")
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


@pytest.fixture
def odds() -> RecordRepository[OddsQuote]:
    return InMemoryRecordRepository[OddsQuote]()


@pytest.fixture
def results() -> RecordRepository[MatchResult]:
    return InMemoryRecordRepository[MatchResult]()


@pytest.fixture
def sample_fixture() -> Fixture:
    """One finished Arsenal-Chelsea fixture, kicking off at `KICKOFF`."""
    return Fixture(
        competition_id=_COMPETITION_ID,
        season_id=_SEASON_ID,
        home_team_id=_HOME_TEAM,
        away_team_id=_AWAY_TEAM,
        kickoff_utc=KICKOFF,
        status=MatchStatus.FINISHED,
        ingested_at=KICKOFF,
        sources=(
            SourceRef(
                provider_id="test", provider_native_id="ARS-CHE-2026-01-01", retrieved_at=KICKOFF
            ),
        ),
    )


@pytest.fixture
def make_result(sample_fixture: Fixture) -> Callable[[int, int], MatchResult]:
    def _make(home_goals: int, away_goals: int) -> MatchResult:
        return MatchResult(
            fixture_id=sample_fixture.canonical_id,
            kickoff_utc=KICKOFF,
            full_time=Score(home=home_goals, away=away_goals),
            status=MatchStatus.FINISHED,
            ingested_at=KICKOFF + timedelta(hours=2),
            sources=(
                SourceRef(
                    provider_id="test",
                    provider_native_id=str(sample_fixture.canonical_id),
                    retrieved_at=KICKOFF + timedelta(hours=2),
                ),
            ),
        )

    return _make

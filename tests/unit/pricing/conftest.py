"""Shared fixtures for pricing-layer tests that need real repositories.

`overround.py` and `expected_value.py` are pure functions with no repository
dependency, so their own test suites need none of this. `clv.py` (M11
commit 3) resolves closing quotes and match results from
`RecordRepository`, the same contract `tests/unit/backtest/conftest.py`
fakes for the backtest engine -- redefined here, not imported, per
`tests/conftest.py`'s own rule that shared fakes stay local to the suite
that tests them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import Runner
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.data.storage.ports import RecordRepository

PROVIDER_ID = "fake_provider"


def _fixture_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.FIXTURE, name)


class InMemoryRecordRepository[RecordT: CanonicalRecord]:
    """A minimal `RecordRepository` fake, including `require`'s real
    fail-loudly contract (`RecordNotFoundError`), since `clv.py` calls it
    directly rather than the `get`-then-raise pattern `backtest.engine`
    uses."""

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
def fixture_id() -> Callable[[str], CanonicalId]:
    return _fixture_id


@pytest.fixture
def make_match_result() -> Callable[..., MatchResult]:
    def _make(
        fixture_name: str,
        home_goals: int,
        away_goals: int,
        *,
        kickoff_utc: datetime | None = None,
        ingested_at: datetime | None = None,
    ) -> MatchResult:
        fid = _fixture_id(fixture_name)
        kickoff = kickoff_utc or datetime(2026, 1, 1, 15, 0, tzinfo=UTC)
        when = ingested_at or kickoff
        return MatchResult(
            fixture_id=fid,
            kickoff_utc=kickoff,
            full_time=Score(home=home_goals, away=away_goals),
            status=MatchStatus.FINISHED,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=str(fid),
                    retrieved_at=when,
                ),
            ),
        )

    return _make


@pytest.fixture
def make_odds_quote() -> Callable[..., OddsQuote]:
    def _make(
        fixture_name: str,
        runner: Runner,
        price: str,
        observed_at: datetime,
        *,
        bookmaker: str = "TestBook",
        ingested_at: datetime | None = None,
    ) -> OddsQuote:
        fid = _fixture_id(fixture_name)
        when = ingested_at or observed_at
        return OddsQuote(
            fixture_id=fid,
            bookmaker=bookmaker,
            runner=runner,
            side=OddsSide.BACK,
            price=Decimal(price),
            observed_at=observed_at,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=f"{fid}-{bookmaker}-{observed_at}",
                    retrieved_at=when,
                ),
            ),
        )

    return _make

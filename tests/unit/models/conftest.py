"""Shared fixtures for the models test suite: an in-memory `RecordRepository`
fake and `MatchResult`/`OddsQuote` builders, for `test_evaluation.py` and any
other model test exercising `backtest.engine.evaluate` end to end.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from decimal import Decimal

import pytest

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import Runner
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.data.storage.ports import RecordRepository

PROVIDER_ID = "fake_provider"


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


@pytest.fixture
def odds() -> RecordRepository[OddsQuote]:
    return InMemoryRecordRepository[OddsQuote]()


@pytest.fixture
def results() -> RecordRepository[MatchResult]:
    return InMemoryRecordRepository[MatchResult]()


@pytest.fixture
def fixture_id() -> Callable[[str], CanonicalId]:
    return lambda name: derive_canonical_id(EntityType.FIXTURE, name)


@pytest.fixture
def make_match_result() -> Callable[..., MatchResult]:
    def _make(
        fixture_id: CanonicalId,
        home_goals: int,
        away_goals: int,
        *,
        kickoff_utc: datetime,
        ingested_at: datetime | None = None,
    ) -> MatchResult:
        when = ingested_at or kickoff_utc
        return MatchResult(
            fixture_id=fixture_id,
            kickoff_utc=kickoff_utc,
            full_time=Score(home=home_goals, away=away_goals),
            status=MatchStatus.FINISHED,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID, provider_native_id=str(fixture_id), retrieved_at=when
                ),
            ),
        )

    return _make


@pytest.fixture
def make_odds_quote() -> Callable[..., OddsQuote]:
    def _make(
        fixture_id: CanonicalId,
        runner: Runner,
        price: str,
        observed_at: datetime,
        *,
        ingested_at: datetime | None = None,
        bookmaker: str = "TestBook",
    ) -> OddsQuote:
        when = ingested_at or observed_at
        return OddsQuote(
            fixture_id=fixture_id,
            bookmaker=bookmaker,
            runner=runner,
            side=OddsSide.BACK,
            price=Decimal(price),
            observed_at=observed_at,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=f"{fixture_id}-{bookmaker}-{observed_at}",
                    retrieved_at=when,
                ),
            ),
        )

    return _make

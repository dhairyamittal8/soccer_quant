"""Shared fixtures for risk-layer integration tests.

`simulation.py` (M12 commit 2) and `metrics.py` (M12 commit 3) both prove
composition by driving the real M5 backtest engine and M11 settlement --
`evaluate()` -> `settle_outcomes()` -> the risk layer -- so
`test_simulation_integration.py` and `test_metrics_integration.py` each
grew a byte-identical copy of the same `RecordRepository` fake and the
same `MatchResult`/`OddsQuote`/`Prediction` builders. This is that fake
and those builders, consolidated once for this directory, the same move
M11's completion commit made for `tests/integration/pricing/` and M7's
made for a `FeatureDefinitionRepository` fake duplicated across six files.

`test_staking_integration.py` and `test_gate_integration.py` need none of
it: neither drives the backtest engine, so neither needs a repository at
all.

Per `tests/conftest.py`'s own rule, this stays local to the suite that
uses it rather than moving to the root conftest.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.data.storage.ports import RecordRepository

PREDICTION_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
KICKOFF = datetime(2026, 1, 1, 15, 0, tzinfo=UTC)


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


def _fixture_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.FIXTURE, name)


@pytest.fixture
def odds() -> RecordRepository[OddsQuote]:
    return InMemoryRecordRepository[OddsQuote]()


@pytest.fixture
def results() -> RecordRepository[MatchResult]:
    return InMemoryRecordRepository[MatchResult]()


@pytest.fixture
def make_result() -> Callable[[str, int, int], MatchResult]:
    """A finished `MatchResult` for the named fixture, kicking off at
    `KICKOFF` and ingested two hours later (after the match, as a real
    result is)."""

    def _make(name: str, home_goals: int, away_goals: int) -> MatchResult:
        fid = _fixture_id(name)
        return MatchResult(
            fixture_id=fid,
            kickoff_utc=KICKOFF,
            full_time=Score(home=home_goals, away=away_goals),
            status=MatchStatus.FINISHED,
            ingested_at=KICKOFF + timedelta(hours=2),
            sources=(
                SourceRef(
                    provider_id="test",
                    provider_native_id=str(fid),
                    retrieved_at=KICKOFF + timedelta(hours=2),
                ),
            ),
        )

    return _make


@pytest.fixture
def make_quote() -> Callable[[str, str], OddsQuote]:
    """A home-side `OddsQuote` observed strictly before `PREDICTION_TIME`
    and known by it -- eligible as a signal-time price under ADR-0010, so
    `backtest.engine.evaluate` resolves it rather than marking the
    prediction `price_unavailable`."""

    def _make(name: str, price: str) -> OddsQuote:
        fid = _fixture_id(name)
        return OddsQuote(
            fixture_id=fid,
            bookmaker="TestBook",
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            side=OddsSide.BACK,
            price=Decimal(price),
            observed_at=PREDICTION_TIME - timedelta(minutes=10),
            ingested_at=PREDICTION_TIME - timedelta(minutes=5),
            sources=(
                SourceRef(
                    provider_id="test",
                    provider_native_id="home-odds",
                    retrieved_at=PREDICTION_TIME - timedelta(minutes=5),
                ),
            ),
        )

    return _make


@pytest.fixture
def make_prediction() -> Callable[[str, float], Prediction]:
    """A home-side Match Winner `Prediction` for the named fixture."""

    def _make(name: str, probability: float) -> Prediction:
        return Prediction(
            fixture_id=_fixture_id(name),
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=probability,
            confidence=0.8,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )

    return _make

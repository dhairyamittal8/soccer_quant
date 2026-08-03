"""Integration tests for the backtest engine with real canonical schemas."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.backtest.engine import evaluate
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide

PREDICTION_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
KICKOFF = datetime(2026, 1, 1, 15, 0, tzinfo=UTC)

_COMPETITION_ID = derive_canonical_id(EntityType.COMPETITION, "Premier League", "ENG")
_SEASON_ID = derive_canonical_id(EntityType.SEASON, _COMPETITION_ID, "2025-2026")
_HOME_TEAM = derive_canonical_id(EntityType.TEAM, "Arsenal", "ENG")
_AWAY_TEAM = derive_canonical_id(EntityType.TEAM, "Chelsea", "ENG")


def _fixture_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.FIXTURE, name)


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


class TestBacktestEngineIntegration:
    def test_a_correct_home_prediction_evaluates_with_low_brier_score(self) -> None:
        fixture = Fixture(
            competition_id=_COMPETITION_ID,
            season_id=_SEASON_ID,
            home_team_id=_HOME_TEAM,
            away_team_id=_AWAY_TEAM,
            kickoff_utc=KICKOFF,
            status=MatchStatus.FINISHED,
            ingested_at=KICKOFF,
            sources=(
                SourceRef(
                    provider_id="test",
                    provider_native_id="ARS-CHE-2026-01-01",
                    retrieved_at=KICKOFF,
                ),
            ),
        )
        result = MatchResult(
            fixture_id=fixture.canonical_id,
            kickoff_utc=KICKOFF,
            full_time=Score(home=2, away=1),
            status=MatchStatus.FINISHED,
            ingested_at=KICKOFF + timedelta(hours=2),
            sources=(
                SourceRef(
                    provider_id="test",
                    provider_native_id=str(fixture.canonical_id),
                    retrieved_at=KICKOFF + timedelta(hours=2),
                ),
            ),
        )
        quote = OddsQuote(
            fixture_id=fixture.canonical_id,
            bookmaker="TestBook",
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            side=OddsSide.BACK,
            price=Decimal("2.0"),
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

        odds = InMemoryRecordRepository[OddsQuote]()
        results = InMemoryRecordRepository[MatchResult]()
        odds.add_all([quote])
        results.add_all([result])

        prediction = Prediction(
            fixture_id=fixture.canonical_id,
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.7,
            confidence=0.8,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )

        outcome = evaluate([prediction], odds=odds, results=results)

        assert outcome.predictions[0].actual_outcome == 1
        assert outcome.predictions[0].price_unavailable is False
        assert outcome.predictions[0].signal_time_quote is not None
        assert outcome.predictions[0].signal_time_quote.price == Decimal("2.0")
        assert outcome.brier_score == pytest.approx((0.7 - 1.0) ** 2)
        assert outcome.price_available_count == 1
        assert outcome.price_unavailable_count == 0

    def test_a_prediction_with_only_kickoff_odds_has_no_signal_time_price(self) -> None:
        """ADR-0010: a kickoff quote observed at or after prediction time must not
        be used as a pre-match executable price.
        """
        fixture = Fixture(
            competition_id=_COMPETITION_ID,
            season_id=_SEASON_ID,
            home_team_id=_HOME_TEAM,
            away_team_id=_AWAY_TEAM,
            kickoff_utc=KICKOFF,
            status=MatchStatus.FINISHED,
            ingested_at=KICKOFF,
            sources=(
                SourceRef(
                    provider_id="test",
                    provider_native_id="ARS-CHE-2026-01-01",
                    retrieved_at=KICKOFF,
                ),
            ),
        )
        result = MatchResult(
            fixture_id=fixture.canonical_id,
            kickoff_utc=KICKOFF,
            full_time=Score(home=1, away=1),
            status=MatchStatus.FINISHED,
            ingested_at=KICKOFF + timedelta(hours=2),
            sources=(
                SourceRef(
                    provider_id="test",
                    provider_native_id=str(fixture.canonical_id),
                    retrieved_at=KICKOFF + timedelta(hours=2),
                ),
            ),
        )
        # Only a closing quote observed at kickoff, well after the prediction.
        quote = OddsQuote(
            fixture_id=fixture.canonical_id,
            bookmaker="TestBook",
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.DRAW),
            side=OddsSide.BACK,
            price=Decimal("3.4"),
            observed_at=KICKOFF,
            ingested_at=KICKOFF,
            sources=(
                SourceRef(
                    provider_id="test",
                    provider_native_id="draw-closing",
                    retrieved_at=KICKOFF,
                ),
            ),
        )

        odds = InMemoryRecordRepository[OddsQuote]()
        results = InMemoryRecordRepository[MatchResult]()
        odds.add_all([quote])
        results.add_all([result])

        prediction = Prediction(
            fixture_id=fixture.canonical_id,
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.DRAW),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.3,
            confidence=0.8,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )

        outcome = evaluate([prediction], odds=odds, results=results)

        assert outcome.predictions[0].actual_outcome == 1
        assert outcome.predictions[0].price_unavailable is True
        assert outcome.price_available_count == 0
        assert outcome.price_unavailable_count == 1
        # Brier/log loss still computed against the actual outcome.
        assert outcome.brier_score == pytest.approx((0.3 - 1.0) ** 2)

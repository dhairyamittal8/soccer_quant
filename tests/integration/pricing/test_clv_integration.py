"""Integration test for soccer_quant.pricing.clv: proves it composes with the
real M5 backtest engine end to end -- `backtest.engine.evaluate`'s own
`PredictionOutcome` output feeding directly into `track_closing_line_value`,
against real canonical schemas (`Fixture`, `MatchResult`, `OddsQuote`), not
hand-built `PredictionOutcome`s. `overround.py`/`expected_value.py`'s own
integration test proved composition with real schemas for a stateless
computation; this is the equivalent proof for a computation that is itself
one milestone's output feeding directly into another's input.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.backtest.engine import evaluate
from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.pricing.clv import track_closing_line_value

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


def _fixture() -> Fixture:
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


def _result(fixture: Fixture, home_goals: int, away_goals: int) -> MatchResult:
    return MatchResult(
        fixture_id=fixture.canonical_id,
        kickoff_utc=KICKOFF,
        full_time=Score(home=home_goals, away=away_goals),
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


def _quote(
    fixture: Fixture, price: str, observed_at: datetime, *, bookmaker: str = "TestBook"
) -> OddsQuote:
    return OddsQuote(
        fixture_id=fixture.canonical_id,
        bookmaker=bookmaker,
        runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=observed_at,
        ingested_at=observed_at,
        sources=(
            SourceRef(provider_id="test", provider_native_id="home-odds", retrieved_at=observed_at),
        ),
    )


class TestClvIntegration:
    def test_clv_is_tracked_from_a_real_backtest_evaluation(self) -> None:
        fixture = _fixture()
        result = _result(fixture, 2, 1)
        signal_quote = _quote(fixture, "2.50", PREDICTION_TIME - timedelta(minutes=10))
        closing_quote = _quote(fixture, "2.00", KICKOFF - timedelta(minutes=1))

        odds = InMemoryRecordRepository[OddsQuote]()
        results = InMemoryRecordRepository[MatchResult]()
        odds.add_all([signal_quote, closing_quote])
        results.add_all([result])

        prediction = Prediction(
            fixture_id=fixture.canonical_id,
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.55,
            confidence=0.8,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )

        evaluation = evaluate([prediction], odds=odds, results=results)
        summary = track_closing_line_value(evaluation.predictions, odds=odds, results=results)

        assert summary.tracked_count == 1
        assert summary.untracked_count == 0
        tracked = summary.tracked[0]
        assert tracked.signal_price == Decimal("2.50")
        assert tracked.closing_price == Decimal("2.00")
        assert tracked.clv == pytest.approx(2.50 / 2.00 - 1.0)
        assert tracked.clv > 0.0
        assert summary.mean_clv == pytest.approx(tracked.clv)
        assert summary.positive_clv_rate == pytest.approx(1.0)

    def test_a_price_unavailable_evaluation_outcome_stays_untracked(self) -> None:
        """ADR-0010: a prediction the engine already marked `price_unavailable`
        (no eligible signal-time quote) has nothing for CLV to compare, and
        must not be silently paired with a closing quote anyway."""
        fixture = _fixture()
        result = _result(fixture, 1, 1)
        # Only a closing-time quote exists -- ineligible as a signal-time
        # price under ADR-0010, so the engine marks this `price_unavailable`.
        closing_quote = _quote(fixture, "2.00", KICKOFF)

        odds = InMemoryRecordRepository[OddsQuote]()
        results = InMemoryRecordRepository[MatchResult]()
        odds.add_all([closing_quote])
        results.add_all([result])

        prediction = Prediction(
            fixture_id=fixture.canonical_id,
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.4,
            confidence=0.8,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )

        evaluation = evaluate([prediction], odds=odds, results=results)
        assert evaluation.predictions[0].price_unavailable is True

        summary = track_closing_line_value(evaluation.predictions, odds=odds, results=results)

        assert summary.tracked_count == 0
        assert summary.untracked_count == 1

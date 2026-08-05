"""Integration test for soccer_quant.pricing.settlement: proves it composes
with the real M5 backtest engine end to end for Match Winner (the market
`backtest.engine.evaluate` actually produces a `PredictionOutcome` for),
and with real canonical schemas directly for Over/Under and Both Teams To
Score -- the two v1 markets `evaluate()` does not evaluate
(`backtest.engine`'s own module docstring: "M5 scope is Match Winner (1X2)
predictions only"), so `settle()` is exercised against real `Fixture`/
`MatchResult`/`Prediction` objects rather than `evaluate()`'s output for
those two.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from soccer_quant.backtest.engine import evaluate
from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import (
    BothTeamsToScoreRunner,
    BothTeamsToScoreSelection,
    MatchWinnerRunner,
    MatchWinnerSelection,
    OverUnderRunner,
    OverUnderSelection,
)
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.pricing.settlement import settle, settle_outcomes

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


class TestSettlementIntegrationMatchWinner:
    def test_settlement_composes_with_a_real_backtest_evaluation(self) -> None:
        fixture = _fixture()
        result = _result(fixture, 2, 1)
        quote = OddsQuote(
            fixture_id=fixture.canonical_id,
            bookmaker="TestBook",
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            side=OddsSide.BACK,
            price=Decimal("2.00"),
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
            predicted_probability=0.6,
            confidence=0.8,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )

        evaluation = evaluate([prediction], odds=odds, results=results)
        summary = settle_outcomes(evaluation.predictions, stake=Decimal("10"))

        assert summary.settled_count == 1
        assert summary.unsettled_count == 0
        bet = summary.settled[0]
        assert bet.won is True
        assert bet.price == Decimal("2.00")
        assert bet.gross_return == Decimal("20.00")
        assert summary.total_profit == Decimal("10.00")


class TestSettlementIntegrationOverUnderAndBtts:
    def test_over_under_settles_against_a_real_result(self) -> None:
        fixture = _fixture()
        result = _result(fixture, 2, 1)  # total 3

        prediction = Prediction(
            fixture_id=fixture.canonical_id,
            runner=OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.55,
            confidence=0.7,
            feature_set="scoreline_matrix",
            feature_set_version="v1",
        )

        bet = settle(prediction, price=Decimal("1.90"), stake=Decimal("10"), result=result)

        assert bet.won is True
        assert bet.gross_return == Decimal("19.00")

    def test_both_teams_to_score_settles_against_a_real_result(self) -> None:
        fixture = _fixture()
        result = _result(fixture, 0, 2)  # only away scored

        prediction = Prediction(
            fixture_id=fixture.canonical_id,
            runner=BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.NO),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.52,
            confidence=0.7,
            feature_set="scoreline_matrix",
            feature_set_version="v1",
        )

        bet = settle(prediction, price=Decimal("1.80"), stake=Decimal("10"), result=result)

        assert bet.won is True
        assert bet.gross_return == Decimal("18.00")

"""Integration test for soccer_quant.risk.metrics: proves it composes with
the real M5 backtest engine, M11 settlement, and M12 commits 1-2 end to
end -- `backtest.engine.evaluate` -> `pricing.settlement.settle_outcomes`
-> `risk.metrics.portfolio_risk_metrics` for a realized bet sequence, and
`risk.simulation.monte_carlo_bankroll_simulation` ->
`risk.metrics.returns_from_bankroll_paths` -> `value_at_risk`/
`conditional_value_at_risk` for a simulated one -- against real canonical
schemas, not hand-built `SettledBet`/`BankrollPath` objects.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from soccer_quant.backtest.engine import evaluate
from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.pricing.settlement import settle_outcomes
from soccer_quant.risk.metrics import (
    conditional_value_at_risk,
    portfolio_risk_metrics,
    returns_from_bankroll_paths,
    value_at_risk,
)
from soccer_quant.risk.simulation import (
    evaluations_from_settled_bets,
    monte_carlo_bankroll_simulation,
)
from soccer_quant.risk.staking import FractionalKelly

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


def _match_result(name: str, home_goals: int, away_goals: int) -> MatchResult:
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


def _quote(name: str, price: str) -> OddsQuote:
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


def _prediction(name: str, probability: float) -> Prediction:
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


class TestPortfolioMetricsIntegration:
    def test_portfolio_risk_metrics_composes_with_a_real_backtest_and_settlement_run(self) -> None:
        odds = InMemoryRecordRepository[OddsQuote]()
        results = InMemoryRecordRepository[MatchResult]()

        fixtures = [
            ("fx-1", 0.6, "2.0", 2, 0),
            ("fx-2", 0.55, "2.2", 0, 1),
            ("fx-3", 0.52, "1.9", 1, 1),
            ("fx-4", 0.58, "2.1", 3, 0),
        ]
        predictions = []
        for name, probability, price, home_goals, away_goals in fixtures:
            odds.add_all([_quote(name, price)])
            results.add_all([_match_result(name, home_goals, away_goals)])
            predictions.append(_prediction(name, probability))

        evaluation = evaluate(predictions, odds=odds, results=results)
        summary = settle_outcomes(evaluation.predictions, stake=Decimal("10"))

        assert summary.settled_count == 4

        metrics = portfolio_risk_metrics(summary.settled, initial_bankroll=Decimal("1000"))

        assert isinstance(metrics.sharpe_ratio, float)
        assert isinstance(metrics.sortino_ratio, float)
        assert 0.0 <= metrics.maximum_drawdown <= 1.0
        assert isinstance(metrics.value_at_risk, float)
        assert metrics.conditional_value_at_risk >= metrics.value_at_risk

    def test_var_and_cvar_compose_with_a_real_monte_carlo_simulation(self) -> None:
        odds = InMemoryRecordRepository[OddsQuote]()
        results = InMemoryRecordRepository[MatchResult]()
        odds.add_all([_quote("fx-1", "2.10")])
        results.add_all([_match_result("fx-1", 2, 0)])
        prediction = _prediction("fx-1", 0.55)

        evaluation = evaluate([prediction], odds=odds, results=results)
        summary = settle_outcomes(evaluation.predictions, stake=Decimal("10"))
        evaluations = evaluations_from_settled_bets(summary.settled)

        initial_bankroll = Decimal("1000")
        mc_result = monte_carlo_bankroll_simulation(
            evaluations * 20,  # a longer synthetic sequence for a real spread
            FractionalKelly(fraction=0.25),
            initial_bankroll=initial_bankroll,
            n_simulations=100,
            seed=11,
        )

        path_returns = returns_from_bankroll_paths(
            mc_result.paths, initial_bankroll=initial_bankroll
        )
        var = value_at_risk(path_returns, confidence=0.95)
        cvar = conditional_value_at_risk(path_returns, confidence=0.95)

        assert cvar >= var

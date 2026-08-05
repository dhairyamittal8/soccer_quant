"""Integration test for soccer_quant.risk.gate: proves it composes with the
real M11 pricing layer and M12 commits 1-3 end to end -- a real
`pricing.expected_value.ExpectedValue` sized via a real `StakingPolicy`,
disposed by a real `RiskGate`, then replayed through
`risk.simulation.replay_bankroll` and summarized via
`risk.metrics.portfolio_risk_metrics` -- against real canonical schemas,
not hand-built `Order`/`Position` objects alone.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import (
    MatchWinnerRunner,
    MatchWinnerSelection,
    OverUnderRunner,
    OverUnderSelection,
)
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.pricing.expected_value import expected_values
from soccer_quant.pricing.settlement import settle
from soccer_quant.risk.gate import (
    FixtureCorrelationLimit,
    Order,
    RiskGate,
    RiskLimit,
    positions_from_orders,
    propose_and_dispose,
)
from soccer_quant.risk.metrics import portfolio_risk_metrics
from soccer_quant.risk.simulation import replay_bankroll
from soccer_quant.risk.staking import FractionalKelly

PREDICTION_TIME = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
KICKOFF = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)


class TestRiskGateIntegration:
    def test_the_correlation_rule_caps_a_second_market_on_an_already_backed_fixture(self) -> None:
        fixture_id = derive_canonical_id(EntityType.FIXTURE, "Arsenal-Chelsea-2026-03-01")

        # A real 3-way Match Winner book, de-vigged via the real M11 pipeline.
        prices = [Decimal("1.80"), Decimal("3.60"), Decimal("4.50")]
        model_probabilities = [0.50, 0.24, 0.26]
        match_winner_book = expected_values(model_probabilities, prices)
        away_evaluation = match_winner_book[2]  # the model's favoured, positive-EV side

        away_prediction = Prediction(
            fixture_id=fixture_id,
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.AWAY),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=model_probabilities[2],
            confidence=0.8,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )

        policy = FractionalKelly(fraction=0.25)
        gate = RiskGate(
            rules=(FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.05)),)
        )
        bankroll = Decimal("1000")

        # First order on this fixture: nothing open yet.
        first_decision = propose_and_dispose(
            policy, away_evaluation, away_prediction, gate=gate, positions=(), bankroll=bankroll
        )
        assert first_decision.approved_stake > Decimal("0")
        assert first_decision.vetoed is False

        open_positions = positions_from_orders(
            [
                Order(
                    prediction=away_prediction,
                    price=away_evaluation.price,
                    stake=first_decision.approved_stake,
                )
            ]
        )

        # A second, independent market on the SAME fixture: Over/Under 2.5.
        over_under_evaluation = expected_values([0.55, 0.45], [Decimal("2.10"), Decimal("1.75")])[0]
        over_under_prediction = Prediction(
            fixture_id=fixture_id,
            runner=OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.55,
            confidence=0.7,
            feature_set="scoreline_matrix",
            feature_set_version="v1",
        )

        second_decision = propose_and_dispose(
            policy,
            over_under_evaluation,
            over_under_prediction,
            gate=gate,
            positions=open_positions,
            bankroll=bankroll,
        )

        # The correlation rule treats both markets as one pool of risk on
        # one fixture: the second order's headroom is capped by what the
        # first already consumed, not independently allowed up to 5% again.
        cap = Decimal("0.05") * bankroll
        assert second_decision.approved_stake <= cap - first_decision.approved_stake

    def test_a_different_fixture_is_unaffected_and_the_whole_chain_composes_into_portfolio_metrics(
        self,
    ) -> None:
        fixture_a = derive_canonical_id(EntityType.FIXTURE, "fx-a")
        fixture_b = derive_canonical_id(EntityType.FIXTURE, "fx-b")
        policy = FractionalKelly(fraction=0.25)
        gate = RiskGate(
            rules=(FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5)),)
        )
        bankroll = Decimal("1000")

        def _prediction_for(
            fixture_id: CanonicalId, selection: MatchWinnerSelection, probability: float
        ) -> Prediction:
            return Prediction(
                fixture_id=fixture_id,
                runner=MatchWinnerRunner(selection=selection),
                model_version="test-v1",
                prediction_timestamp=PREDICTION_TIME,
                predicted_probability=probability,
                confidence=0.8,
                feature_set="elo_ratings",
                feature_set_version="v1",
            )

        evaluation_a = expected_values(
            [0.6, 0.25, 0.15], [Decimal("2.0"), Decimal("4.0"), Decimal("6.0")]
        )[0]
        evaluation_b = expected_values(
            [0.55, 0.28, 0.17], [Decimal("2.1"), Decimal("3.8"), Decimal("5.5")]
        )[0]

        prediction_a = _prediction_for(fixture_a, MatchWinnerSelection.HOME, 0.6)
        prediction_b = _prediction_for(fixture_b, MatchWinnerSelection.HOME, 0.55)

        decision_a = propose_and_dispose(
            policy, evaluation_a, prediction_a, gate=gate, positions=(), bankroll=bankroll
        )
        decision_b = propose_and_dispose(
            policy, evaluation_b, prediction_b, gate=gate, positions=(), bankroll=bankroll
        )

        assert decision_a.approved_stake == decision_a.order.stake  # unaffected, no shared fixture
        assert decision_b.approved_stake == decision_b.order.stake

        # Settle both, reusing M11 directly, and feed the realized bets
        # into Commit 2's replay and Commit 3's portfolio metrics.
        result_a = MatchResult(
            fixture_id=fixture_a,
            kickoff_utc=KICKOFF,
            full_time=Score(home=2, away=0),
            status=MatchStatus.FINISHED,
            ingested_at=KICKOFF,
            sources=(
                SourceRef(provider_id="test", provider_native_id="fx-a", retrieved_at=KICKOFF),
            ),
        )
        result_b = MatchResult(
            fixture_id=fixture_b,
            kickoff_utc=KICKOFF,
            full_time=Score(home=0, away=1),
            status=MatchStatus.FINISHED,
            ingested_at=KICKOFF,
            sources=(
                SourceRef(provider_id="test", provider_native_id="fx-b", retrieved_at=KICKOFF),
            ),
        )

        bet_a = settle(
            prediction_a,
            price=decision_a.order.price,
            stake=decision_a.approved_stake,
            result=result_a,
        )
        bet_b = settle(
            prediction_b,
            price=decision_b.order.price,
            stake=decision_b.approved_stake,
            result=result_b,
        )

        path = replay_bankroll([bet_a, bet_b], policy, initial_bankroll=bankroll)
        assert len(path.bankroll_history) == 3

        metrics = portfolio_risk_metrics([bet_a, bet_b], initial_bankroll=bankroll)
        assert metrics.conditional_value_at_risk >= metrics.value_at_risk

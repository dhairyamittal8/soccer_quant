"""Integration test for soccer_quant.risk.simulation: proves it composes
with the real M5 backtest engine and M11 pricing layer end to end --
`backtest.engine.evaluate` -> `pricing.settlement.settle_outcomes` ->
`risk.simulation.replay_bankroll`/`evaluations_from_settled_bets` ->
`monte_carlo_bankroll_simulation`, against real canonical schemas, not
hand-built `SettledBet`/`ExpectedValue` objects.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

from soccer_quant.backtest.engine import evaluate
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.pricing.settlement import settle_outcomes
from soccer_quant.risk.simulation import (
    evaluations_from_settled_bets,
    monte_carlo_bankroll_simulation,
    replay_bankroll,
)
from soccer_quant.risk.staking import FlatStaking, FractionalKelly


class TestSimulationIntegration:
    def test_replay_bankroll_composes_with_a_real_backtest_and_settlement_run(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_quote: Callable[[str, str], OddsQuote],
        make_result: Callable[[str, int, int], MatchResult],
        make_prediction: Callable[[str, float], Prediction],
    ) -> None:
        fixtures = [
            ("fx-1", 0.6, "2.0", 2, 0),  # home win, prediction correct
            ("fx-2", 0.55, "2.2", 0, 1),  # home selection, away won -- lost
            ("fx-3", 0.52, "1.9", 1, 1),  # draw -- home selection lost
        ]
        predictions = []
        for name, probability, price, home_goals, away_goals in fixtures:
            odds.add_all([make_quote(name, price)])
            results.add_all([make_result(name, home_goals, away_goals)])
            predictions.append(make_prediction(name, probability))

        evaluation = evaluate(predictions, odds=odds, results=results)
        summary = settle_outcomes(evaluation.predictions, stake=Decimal("10"))

        assert summary.settled_count == 3

        path = replay_bankroll(
            summary.settled, FlatStaking(fraction=Decimal("0.05")), initial_bankroll=Decimal("1000")
        )

        assert len(path.bankroll_history) == 4  # initial + 3 real settled bets
        assert path.final_bankroll != Decimal("1000")

    def test_monte_carlo_simulation_composes_with_real_settled_bets(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_quote: Callable[[str, str], OddsQuote],
        make_result: Callable[[str, int, int], MatchResult],
        make_prediction: Callable[[str, float], Prediction],
    ) -> None:
        odds.add_all([make_quote("fx-1", "2.10")])
        results.add_all([make_result("fx-1", 2, 0)])
        prediction = make_prediction("fx-1", 0.55)

        evaluation = evaluate([prediction], odds=odds, results=results)
        summary = settle_outcomes(evaluation.predictions, stake=Decimal("10"))

        evaluations = evaluations_from_settled_bets(summary.settled)
        result = monte_carlo_bankroll_simulation(
            evaluations,
            FractionalKelly(fraction=0.25),
            initial_bankroll=Decimal("1000"),
            n_simulations=100,
            seed=3,
        )

        assert len(result.paths) == 100
        assert 0.0 <= result.risk_of_ruin <= 1.0

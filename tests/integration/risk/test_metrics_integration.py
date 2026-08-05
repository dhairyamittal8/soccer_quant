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

from collections.abc import Callable
from decimal import Decimal

from soccer_quant.backtest.engine import evaluate
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository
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


class TestPortfolioMetricsIntegration:
    def test_portfolio_risk_metrics_composes_with_a_real_backtest_and_settlement_run(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_quote: Callable[[str, str], OddsQuote],
        make_result: Callable[[str, int, int], MatchResult],
        make_prediction: Callable[[str, float], Prediction],
    ) -> None:
        fixtures = [
            ("fx-1", 0.6, "2.0", 2, 0),
            ("fx-2", 0.55, "2.2", 0, 1),
            ("fx-3", 0.52, "1.9", 1, 1),
            ("fx-4", 0.58, "2.1", 3, 0),
        ]
        predictions = []
        for name, probability, price, home_goals, away_goals in fixtures:
            odds.add_all([make_quote(name, price)])
            results.add_all([make_result(name, home_goals, away_goals)])
            predictions.append(make_prediction(name, probability))

        evaluation = evaluate(predictions, odds=odds, results=results)
        summary = settle_outcomes(evaluation.predictions, stake=Decimal("10"))

        assert summary.settled_count == 4

        metrics = portfolio_risk_metrics(summary.settled, initial_bankroll=Decimal("1000"))

        assert isinstance(metrics.sharpe_ratio, float)
        assert isinstance(metrics.sortino_ratio, float)
        assert 0.0 <= metrics.maximum_drawdown <= 1.0
        assert isinstance(metrics.value_at_risk, float)
        assert metrics.conditional_value_at_risk >= metrics.value_at_risk

    def test_var_and_cvar_compose_with_a_real_monte_carlo_simulation(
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

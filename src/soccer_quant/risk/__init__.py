"""Kelly and fractional Kelly sizing, Monte Carlo bankroll simulation, risk
of ruin, and portfolio risk metrics (Sharpe, Sortino, max drawdown, VaR,
CVaR). See docs/ARCHITECTURE.md §7.

`staking.py` (M12 commit 1) has the staking-policy interface and its four
ADR-0004 implementations (full Kelly, fractional Kelly, flat staking, and
the "custom" extensibility the `StakingPolicy` `Protocol` gives for free).
`simulation.py` (M12 commit 2) has Monte Carlo bankroll simulation and Risk
of Ruin, plus a deterministic same-sequence policy-comparison replay
(ADR-0004). `metrics.py` (M12 commit 3) has the five portfolio risk
metrics ARCHITECTURE.md §7 names -- Sharpe, Sortino, maximum drawdown, VaR,
CVaR -- over either a realized settled-bet sequence or a Commit 2 Monte
Carlo result. The independent risk gate lands in a later M12 commit.
"""

from __future__ import annotations

from soccer_quant.risk.metrics import (
    PortfolioRiskMetrics,
    conditional_value_at_risk,
    equity_curve_from_settled_bets,
    maximum_drawdown,
    portfolio_risk_metrics,
    returns_from_bankroll_paths,
    returns_from_settled_bets,
    sharpe_ratio,
    sortino_ratio,
    value_at_risk,
)
from soccer_quant.risk.simulation import (
    BankrollPath,
    MonteCarloResult,
    evaluations_from_settled_bets,
    monte_carlo_bankroll_simulation,
    replay_bankroll,
    risk_of_ruin,
)
from soccer_quant.risk.staking import (
    FlatStaking,
    FractionalKelly,
    FullKelly,
    StakingPolicy,
    default_policy,
)

__all__ = [
    "BankrollPath",
    "FlatStaking",
    "FractionalKelly",
    "FullKelly",
    "MonteCarloResult",
    "PortfolioRiskMetrics",
    "StakingPolicy",
    "conditional_value_at_risk",
    "default_policy",
    "equity_curve_from_settled_bets",
    "evaluations_from_settled_bets",
    "maximum_drawdown",
    "monte_carlo_bankroll_simulation",
    "portfolio_risk_metrics",
    "replay_bankroll",
    "returns_from_bankroll_paths",
    "returns_from_settled_bets",
    "risk_of_ruin",
    "sharpe_ratio",
    "sortino_ratio",
    "value_at_risk",
]

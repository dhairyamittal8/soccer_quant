"""Kelly and fractional Kelly sizing, Monte Carlo bankroll simulation, risk
of ruin, and portfolio risk metrics (Sharpe, Sortino, max drawdown, VaR,
CVaR). See docs/ARCHITECTURE.md §7.

`staking.py` (M12 commit 1) has the staking-policy interface and its four
ADR-0004 implementations (full Kelly, fractional Kelly, flat staking, and
the "custom" extensibility the `StakingPolicy` `Protocol` gives for free).
`simulation.py` (M12 commit 2) has Monte Carlo bankroll simulation and Risk
of Ruin, plus a deterministic same-sequence policy-comparison replay
(ADR-0004). Portfolio risk metrics and the independent risk gate land in
later M12 commits.
"""

from __future__ import annotations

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
    "StakingPolicy",
    "default_policy",
    "evaluations_from_settled_bets",
    "monte_carlo_bankroll_simulation",
    "replay_bankroll",
    "risk_of_ruin",
]

"""Kelly and fractional Kelly sizing, Monte Carlo bankroll simulation, risk
of ruin, and portfolio risk metrics (Sharpe, Sortino, max drawdown, VaR,
CVaR). See docs/ARCHITECTURE.md §7.

`staking.py` (M12 commit 1) has the staking-policy interface and its four
ADR-0004 implementations (full Kelly, fractional Kelly, flat staking, and
the "custom" extensibility the `StakingPolicy` `Protocol` gives for free).
Monte Carlo bankroll simulation, risk of ruin, and the independent risk
gate land in later M12 commits.
"""

from __future__ import annotations

from soccer_quant.risk.staking import (
    FlatStaking,
    FractionalKelly,
    FullKelly,
    StakingPolicy,
    default_policy,
)

__all__ = [
    "FlatStaking",
    "FractionalKelly",
    "FullKelly",
    "StakingPolicy",
    "default_policy",
]

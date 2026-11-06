"""Monte Carlo risk of ruin for a strategy's bets, under live sizing rules.

Reuses `risk.simulation.monte_carlo_bankroll_simulation`. That simulator
draws each outcome with `ExpectedValue.model_probability`, so the
probability we pass *is* the assumed truth. We run it twice:

- **model-true**: outcomes drawn from the strategy's own probability. This
  is what you'd believe if the model were right (optimistic).
- **market-true**: outcomes drawn from the Pinnacle no-vig *closing*
  probability, recovered from each bet's CLV (`p_close = (clv + 1) / price`).
  This is the honest view, because the closing line is the best available
  estimate of the truth.

Staking is the live ArbForge policy (0.25 Kelly with the 5% cap, step
rounding and min bet) applied to the bet's own model probability: we size
as the strategy would, but nature follows the truth. Ruin means the
bankroll falling below the min bet, when no further bet can be placed. With
stakes shrinking alongside the bankroll, ruin is rare, so `p_halved` (the
share of paths ending below half the starting bankroll) is the more
informative risk number.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from soccer_quant.arbforge.backtest.replay import BetRecord
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.sizing import size_ev_bet
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.risk.simulation import monte_carlo_bankroll_simulation


@dataclass(frozen=True, slots=True)
class _ArbForgePolicy:
    """`risk.staking.StakingPolicy` adapter. The simulator passes an
    evaluation whose `model_probability` is the assumed truth, so the stake
    is computed from `market_probability`, which carries the strategy's
    own belief."""

    settings: ArbForgeSettings

    def propose_stake(self, evaluation: ExpectedValue, *, bankroll: Decimal) -> Decimal:
        belief = evaluation.market_probability
        own = ExpectedValue(
            model_probability=belief,
            market_probability=belief,
            price=evaluation.price,
            expected_value=belief * float(evaluation.price) - 1.0,
            edge=0.0,
        )
        if bankroll < self.settings.min_bet:
            return Decimal(0)
        return size_ev_bet(own, self.settings, bankroll=bankroll).stake


@dataclass(frozen=True, slots=True)
class RuinAnalysis:
    n_bets: int
    simulations: int
    model_true_ruin: float
    market_true_ruin: float | None
    model_true_median: Decimal
    market_true_median: Decimal | None
    model_true_p_halved: float
    """Share of paths ending below half the starting bankroll."""
    market_true_p_halved: float | None


def _evaluations(bets: Sequence[BetRecord], *, market_true: bool) -> list[ExpectedValue]:
    out: list[ExpectedValue] = []
    for b in bets:
        truth = b.probability
        if market_true:
            if b.clv is None:
                continue
            truth = min(max((b.clv + 1.0) / float(b.price), 0.0), 1.0)
        out.append(
            ExpectedValue(
                model_probability=truth,  # what the simulator draws outcomes from
                market_probability=b.probability,  # the strategy's belief, used for sizing
                price=b.price,
                expected_value=truth * float(b.price) - 1.0,
                edge=0.0,
            )
        )
    return out


def ruin_analysis(
    bets: Sequence[BetRecord],
    settings: ArbForgeSettings,
    *,
    simulations: int = 1000,
    seed: int = 0,
) -> RuinAnalysis | None:
    if not bets:
        return None
    policy = _ArbForgePolicy(settings)
    model = monte_carlo_bankroll_simulation(
        _evaluations(bets, market_true=False),
        policy,
        initial_bankroll=settings.bankroll,
        n_simulations=simulations,
        seed=seed,
        ruin_threshold=settings.min_bet - Decimal("0.01"),
    )
    market_evals = _evaluations(bets, market_true=True)
    market = (
        monte_carlo_bankroll_simulation(
            market_evals,
            policy,
            initial_bankroll=settings.bankroll,
            n_simulations=simulations,
            seed=seed,
            ruin_threshold=settings.min_bet - Decimal("0.01"),
        )
        if market_evals
        else None
    )
    half = settings.bankroll / 2

    def p_halved(paths: Sequence[Any]) -> float:
        return float(sum(p.final_bankroll < half for p in paths)) / len(paths)

    return RuinAnalysis(
        n_bets=len(bets),
        simulations=simulations,
        model_true_ruin=model.risk_of_ruin,
        market_true_ruin=market.risk_of_ruin if market else None,
        model_true_median=model.median_final_bankroll,
        market_true_median=market.median_final_bankroll if market else None,
        model_true_p_halved=p_halved(model.paths),
        market_true_p_halved=p_halved(market.paths) if market else None,
    )

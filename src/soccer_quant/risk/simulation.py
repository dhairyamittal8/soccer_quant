"""Monte Carlo bankroll simulation and Risk of Ruin. `docs/ROADMAP.md` M12 /
`docs/ARCHITECTURE.md` §7: "Monte Carlo bankroll simulation, risk of ruin."

Builds directly on Commit 1's `risk.staking.StakingPolicy` and M11's
`pricing.expected_value.ExpectedValue` rather than inventing a parallel
notion of "a bet": every step calls `policy.propose_stake(evaluation,
bankroll=...)` exactly as Commit 1 defines it, and every opportunity
simulated is a real `ExpectedValue` -- either one M11's own
`expected_value.expected_values` produced against a live book, or one
recovered from an M11 commit 4 `pricing.settlement.SettledBet` via
`evaluations_from_settled_bets` below. Neither this module nor that
function re-implements settlement (no outcome is re-resolved against a
`MatchResult`) or pricing (no price is re-devigged) -- they consume
already-computed evaluations and already-settled bets exactly as produced.

**Two distinct simulation modes, sharing one bankroll-stepping primitive
(`_apply_bet`), because they answer different questions:**

- `replay_bankroll` is deterministic: it walks a real, already-settled bet
  sequence (`SettledBet.won`, the actual historical outcome) once, sizing
  each bet under whatever `StakingPolicy` is passed in. This is exactly
  ADR-0004's "backtests should report results across policies — 25% Kelly
  against flat staking against full Kelly on the same bet sequence" --
  three calls with three policies, the same sequence, no randomness needed
  because the question is "how would a different policy have sized these
  same real outcomes," not "what else might have happened."
- `monte_carlo_bankroll_simulation` is stochastic: for each of many
  simulated paths, it draws a *fresh* win/lose per opportunity from
  `evaluation.model_probability`, because the question Risk of Ruin
  answers is different again -- "if the model's stated probabilities are
  accurate, what is the *distribution* of possible bankroll trajectories,"
  not "replay the one history that happened." A single realized backtest
  is one draw from that distribution; Risk of Ruin needs many.
  `evaluations_from_settled_bets` deliberately extracts only
  `model_probability` and `price` from each `SettledBet` -- never `.won`
  -- because reusing the historical outcome here would make every
  simulated path identical to the one that already happened, defeating
  the entire point of simulating alternatives.

**Ruin is bankroll reaching `ruin_threshold` (0 by default), checked after
every bet, and a path stops there.** This is not an arbitrary modelling
choice: every `StakingPolicy.propose_stake` implementation in
`risk.staking` already raises `DomainError` for a non-positive bankroll
(`_require_positive_bankroll`), so continuing to stake past ruin is not an
option this module invents around -- it is a constraint Commit 1 already
enforces. A stake can reach but never exceed the current bankroll for any
of Commit 1's three built-in policies (each computes a fraction of
bankroll in `(0, 1]`), so a loss can zero a bankroll exactly but never
drive it negative.

**Risk of Ruin is the fraction of simulated paths that are ever ruined**,
not the fraction ending below the threshold -- the standard gambler's-ruin
definition, and the reason ruin is checked at every step rather than only
at the final one.
"""

from __future__ import annotations

import random
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from soccer_quant.core.exceptions import DomainError
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.pricing.settlement import SettledBet
from soccer_quant.risk.staking import StakingPolicy

_ZERO = Decimal("0")

_OutcomeDrawer = Callable[[ExpectedValue, int], bool]
"""Given the opportunity being staked and its index, returns whether it
won. `replay_bankroll` looks up the real, already-settled outcome;
`monte_carlo_bankroll_simulation` draws a fresh random one."""


@dataclass(frozen=True, slots=True)
class BankrollPath:
    """One bankroll trajectory: its value before each bet and after the last."""

    bankroll_history: tuple[Decimal, ...]
    """`bankroll_history[0]` is the starting bankroll; `bankroll_history[i]`
    is the bankroll after the `i`-th bet. Length is `len(evaluations) + 1`,
    or shorter if the path was ruined before every bet was played."""
    ruined: bool
    ruin_index: int | None
    """Which bet (0-indexed into the original `evaluations`) first left the
    bankroll at or below the ruin threshold. `None` if never ruined."""

    @property
    def final_bankroll(self) -> Decimal:
        return self.bankroll_history[-1]


def _apply_bet(bankroll: Decimal, *, stake: Decimal, price: Decimal, won: bool) -> Decimal:
    """The bankroll after one settled stake: `+ stake*(price-1)` if won,
    `- stake` if lost. Shared by both simulation modes below -- the only
    piece of "what does a bet do to a bankroll" logic in this module."""
    return bankroll + stake * (price - Decimal("1")) if won else bankroll - stake


def _walk(
    evaluations: Sequence[ExpectedValue],
    policy: StakingPolicy,
    *,
    initial_bankroll: Decimal,
    ruin_threshold: Decimal,
    draw_outcome: _OutcomeDrawer,
) -> BankrollPath:
    history = [initial_bankroll]
    bankroll = initial_bankroll
    for index, evaluation in enumerate(evaluations):
        stake = policy.propose_stake(evaluation, bankroll=bankroll)
        won = draw_outcome(evaluation, index)
        bankroll = _apply_bet(bankroll, stake=stake, price=evaluation.price, won=won)
        history.append(bankroll)
        if bankroll <= ruin_threshold:
            return BankrollPath(bankroll_history=tuple(history), ruined=True, ruin_index=index)
    return BankrollPath(bankroll_history=tuple(history), ruined=False, ruin_index=None)


def replay_bankroll(
    settled: Sequence[SettledBet],
    policy: StakingPolicy,
    *,
    initial_bankroll: Decimal,
    ruin_threshold: Decimal = _ZERO,
) -> BankrollPath:
    """Deterministically replay a real, already-settled bet sequence under
    `policy`, re-sizing every bet from scratch rather than reusing whatever
    stake it actually settled at (ADR-0004: comparing policies "on the same
    bet sequence").

    Args:
        settled: Real settled bets, e.g. `pricing.settlement
            .SettlementSummary.settled` -- reused directly, in original
            order. Each bet's actual historical outcome (`.won`) is used;
            only its stake is discarded and replaced by `policy`'s own.
        policy: The staking policy to size every bet under.
        initial_bankroll: Starting bankroll. Must be positive.
        ruin_threshold: Bankroll at or below which the path is ruined.

    Returns:
        The resulting `BankrollPath`.

    Raises:
        DomainError: If `initial_bankroll` is not positive (raised by
            `policy.propose_stake` itself, per `risk.staking`).
    """
    evaluations = evaluations_from_settled_bets(settled)
    outcomes = [bet.won for bet in settled]
    return _walk(
        evaluations,
        policy,
        initial_bankroll=initial_bankroll,
        ruin_threshold=ruin_threshold,
        draw_outcome=lambda _evaluation, index: outcomes[index],
    )


@dataclass(frozen=True, slots=True)
class MonteCarloResult:
    """Aggregated Monte Carlo bankroll simulation over many simulated paths."""

    paths: tuple[BankrollPath, ...]
    risk_of_ruin: float
    """Fraction of `paths` that were ever ruined."""
    mean_final_bankroll: Decimal
    median_final_bankroll: Decimal


def risk_of_ruin(paths: Sequence[BankrollPath]) -> float:
    """The fraction of `paths` that were ever ruined. `0.0` for an empty
    sequence -- no simulated path, no observed ruin."""
    if not paths:
        return 0.0
    return sum(1 for path in paths if path.ruined) / len(paths)


def monte_carlo_bankroll_simulation(
    evaluations: Sequence[ExpectedValue],
    policy: StakingPolicy,
    *,
    initial_bankroll: Decimal,
    n_simulations: int,
    seed: int | None = None,
    ruin_threshold: Decimal = _ZERO,
) -> MonteCarloResult:
    """Simulate `n_simulations` independent bankroll paths against the same
    sequence of opportunities, each path drawing its own random win/lose
    per opportunity from `evaluation.model_probability`.

    Args:
        evaluations: The betting opportunities to simulate, in order, one
            `ExpectedValue` each -- from a live book (`expected_value
            .expected_values`) or historical bets
            (`evaluations_from_settled_bets`).
        policy: The staking policy sizing every simulated bet.
        initial_bankroll: Starting bankroll for every path. Must be
            positive.
        n_simulations: Number of independent paths to simulate. Must be
            positive.
        seed: Seeds the shared `random.Random` driving every path, for a
            reproducible result given the same inputs -- `None` draws from
            OS randomness and is not reproducible, the same distinction
            `models.bayesian.fit`'s own `random_seed` makes.
        ruin_threshold: Bankroll at or below which a path is ruined.

    Returns:
        A `MonteCarloResult` with every simulated path, the empirical
        `risk_of_ruin`, and the mean/median final bankroll.

    Raises:
        DomainError: If `n_simulations` is not positive, or
            `initial_bankroll` is not positive (the latter raised by
            `policy.propose_stake` itself).
    """
    if n_simulations <= 0:
        raise DomainError(f"n_simulations must be positive, got {n_simulations}")

    rng = random.Random(seed)

    def _draw(evaluation: ExpectedValue, _index: int) -> bool:
        return rng.random() < evaluation.model_probability

    paths = tuple(
        _walk(
            evaluations,
            policy,
            initial_bankroll=initial_bankroll,
            ruin_threshold=ruin_threshold,
            draw_outcome=_draw,
        )
        for _ in range(n_simulations)
    )

    final_bankrolls = [path.final_bankroll for path in paths]
    return MonteCarloResult(
        paths=paths,
        risk_of_ruin=risk_of_ruin(paths),
        mean_final_bankroll=statistics.mean(final_bankrolls),
        median_final_bankroll=statistics.median(final_bankrolls),
    )


def evaluations_from_settled_bets(settled: Sequence[SettledBet]) -> tuple[ExpectedValue, ...]:
    """Recover one `ExpectedValue` per settled bet, for staking purposes only.

    Extracts `model_probability` (`SettledBet.prediction.predicted_probability`)
    and `price` (`SettledBet.price`), and computes `expected_value` from
    them with the same `model_probability * price - 1` formula
    `expected_value.py` itself defines -- not a parallel implementation of
    a different computation, the same formula applied to fields a settled
    bet already carries.

    `market_probability` here is the bet's own *raw* implied probability
    (`1 / price`), not a de-vigged one: de-vigging is a whole-book operation
    (`pricing.overround`'s own docstring) and a single settled bet carries
    no book. `edge` follows from it the same way. Neither field is read by
    any `StakingPolicy` in `risk.staking` -- only `.expected_value` and
    `.price` are -- so this is inert for every consumer in this module, not
    a silent stand-in for a real de-vigged comparison a caller might
    mistake it for outside that narrow use.
    """
    result = []
    for bet in settled:
        model_probability = bet.prediction.predicted_probability
        price = bet.price
        raw_implied_probability = 1.0 / float(price)
        result.append(
            ExpectedValue(
                model_probability=model_probability,
                market_probability=raw_implied_probability,
                price=price,
                expected_value=model_probability * float(price) - 1.0,
                edge=model_probability - raw_implied_probability,
            )
        )
    return tuple(result)

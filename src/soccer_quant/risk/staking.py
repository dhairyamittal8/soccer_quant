"""Staking policies: turning one bet's pricing evaluation into a proposed
stake. `docs/ARCHITECTURE.md` §7.1 / ADR-0004.

Builds directly on M11's pricing layer rather than re-deriving any of it.
Every policy here takes a `pricing.expected_value.ExpectedValue` -- the
same market-agnostic artifact `expected_value.expected_values` already
produces from a model's probability and a book's raw price -- so a policy
never re-computes edge or re-touches a raw price itself. Concretely, the
Kelly fraction *is* `ExpectedValue.expected_value` reshaped: the classic
decimal-odds Kelly formula

    f* = p - (1 - p) / (price - 1)

is algebraically `expected_value / (price - 1)` once `expected_value` is
expanded to `p * price - 1` (§7's own definition, `expected_value.py`'s
docstring). `full_kelly_fraction` below computes it exactly that way, so
Commit 2's Monte Carlo simulation and Commit 3's portfolio metrics inherit
the same edge number `pricing.expected_value`/`pricing.clv` already report,
rather than a second, potentially-diverging edge calculation.

**One interface, four policies** (ADR-0004): full Kelly, fractional Kelly
(25% is the ADR-0004 default), flat staking, and "custom" — arbitrary
user-supplied policies implementing the same interface, which is exactly
what `StakingPolicy` being a structural `Protocol` buys for free, the same
role `data.providers.ports.DataProvider` plays for vendor adapters. No
model or pricing module needed a `Protocol` before this: those are all
first-party, closed implementations swapped via a plain `Callable`
parameter (`expected_value.expected_values`' own `devig` argument).
Staking is the first domain concept ADR/ARCHITECTURE explicitly requires
external, arbitrary implementations to satisfy, which is what earns the
heavier interface here.

**Money is `Decimal`, the edge ratio is `float`** -- the same split
`pricing.settlement` already draws between actual currency (`Decimal`,
where exactness is the point) and dimensionless ratios (`float`, matching
`expected_value.py`/`clv.py`). `bankroll` and every proposed stake are
`Decimal`; the Kelly fraction itself is a `float` until the final
multiplication, converted via `Decimal(str(...))` rather than
`Decimal(fraction)` -- `core.predictions.Prediction`'s own
`_derive_or_verify_fair_odds` uses the same conversion, for the same
reason: constructing a `Decimal` directly from a `float` inherits that
float's binary rounding error, and going through its decimal string
repr does not.

**`FullKelly`'s fraction never exceeds 1 for valid inputs, so this module
does not clamp its upper bound.** `f* = p - (1 - p) / (price - 1)`, and
`(1 - p) / (price - 1) >= 0` for any `p` in `(0, 1]` and `price > 1` (both
enforced at construction by `core.predictions.Prediction.predicted_probability`
and `core.types.DecimalOdds`), so `f* <= p <= 1` always. Only the lower
bound needs an explicit floor: a non-positive edge yields a non-positive
`f*`, which is correctly "propose no stake", not "propose a negative one".

**Staking proposes; it does not dispose.** Nothing in this module caps a
proposed stake against a bankroll limit, a correlation rule, or any other
risk constraint -- ADR-0004's "staking proposes, risk disposes" is a
different, independent layer (the risk gate, a later M12 commit) that
receives this module's output and may veto or shrink it. A policy here
that already capped itself would make that second layer redundant for the
cases it capped and silently absent for the ones it didn't.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, runtime_checkable

from soccer_quant.config.settings import StakingSettings
from soccer_quant.core.exceptions import DomainError
from soccer_quant.pricing.expected_value import ExpectedValue

_ZERO = Decimal("0")


@runtime_checkable
class StakingPolicy(Protocol):
    """A pure function of (pricing evaluation, bankroll) -> proposed stake.

    `ARCHITECTURE.md` §7.1: "A staking policy is a pure function of (edge,
    odds, bankroll state, parameters)." `evaluation` carries edge and odds
    together (`ExpectedValue.edge`/`.price`); `parameters` are whatever a
    concrete policy's own `__init__` takes. No I/O, no engine dependency,
    no venue awareness -- which is what makes every implementation here,
    and any "custom" one a caller supplies, exhaustively property-testable.
    """

    def propose_stake(self, evaluation: ExpectedValue, *, bankroll: Decimal) -> Decimal:
        """Propose a stake for one bet. Never negative; never exceeds `bankroll`."""


def full_kelly_fraction(evaluation: ExpectedValue) -> float:
    """`f* = expected_value / (price - 1)`, floored at zero.

    See the module docstring for the algebraic identity with the classic
    `p - (1-p)/(price-1)` formula, and the proof this never exceeds 1.

    Public because the optimal fraction is worth *reporting* even where it
    is not the fraction staked: a live recommendation states the full
    Kelly fraction alongside what the configured policy actually proposed,
    so the gap between the two -- ADR-0004's deliberate 25% haircut -- is
    visible rather than implicit. Exposed rather than recomputed by the
    caller, so a capital-affecting formula keeps one definition.
    """
    net_odds = float(evaluation.price) - 1.0
    fraction = evaluation.expected_value / net_odds
    return max(0.0, fraction)


def _stake(fraction: float, bankroll: Decimal) -> Decimal:
    return Decimal(str(fraction)) * bankroll


def _require_positive_bankroll(bankroll: Decimal) -> None:
    if bankroll <= _ZERO:
        raise DomainError(f"bankroll must be positive, got {bankroll}")


def _require_unit_fraction(fraction: float, *, label: str) -> None:
    if not (0.0 < fraction <= 1.0):
        raise DomainError(f"{label} must be in (0, 1], got {fraction}")


@dataclass(frozen=True, slots=True)
class FullKelly:
    """Kelly Criterion at full strength: growth-optimal against the *true*
    probability, kept as the analytic reference every fraction below is
    defined against and as a backtest upper bound -- not recommended as an
    operating point (ADR-0004)."""

    def propose_stake(self, evaluation: ExpectedValue, *, bankroll: Decimal) -> Decimal:
        _require_positive_bankroll(bankroll)
        return _stake(full_kelly_fraction(evaluation), bankroll)


@dataclass(frozen=True, slots=True)
class FractionalKelly:
    """Kelly scaled by a fixed fraction -- the standard, robust correction
    for probability-estimation error (ADR-0004). 25% is the platform
    default; 50% is available "once edge estimates are validated live"."""

    fraction: float

    def __post_init__(self) -> None:
        _require_unit_fraction(self.fraction, label="fraction")

    def propose_stake(self, evaluation: ExpectedValue, *, bankroll: Decimal) -> Decimal:
        _require_positive_bankroll(bankroll)
        return _stake(self.fraction * full_kelly_fraction(evaluation), bankroll)


@dataclass(frozen=True, slots=True)
class FlatStaking:
    """A fixed fraction of bankroll on every bet, regardless of edge --
    "the honest baseline: any Kelly variant that cannot beat it in backtest
    is not earning its complexity" (ADR-0004)."""

    fraction: Decimal

    def __post_init__(self) -> None:
        if not (_ZERO < self.fraction <= Decimal("1")):
            raise DomainError(f"fraction must be in (0, 1], got {self.fraction}")

    def propose_stake(self, evaluation: ExpectedValue, *, bankroll: Decimal) -> Decimal:
        # `evaluation` is accepted, not used -- flat staking's entire point
        # is ignoring edge magnitude (ADR-0004); the parameter stays for a
        # uniform `StakingPolicy` call shape across every implementation.
        del evaluation
        _require_positive_bankroll(bankroll)
        return self.fraction * bankroll


def default_policy(settings: StakingSettings) -> FractionalKelly:
    """The platform default: fractional Kelly at `settings.kelly_fraction`
    (25% unless configured otherwise -- ADR-0004, `config.settings
    .StakingSettings`)."""
    return FractionalKelly(fraction=settings.kelly_fraction)

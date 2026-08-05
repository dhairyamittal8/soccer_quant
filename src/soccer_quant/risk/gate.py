"""The independent risk gate: staking proposes, risk disposes.
`docs/ROADMAP.md` M12 / `docs/ARCHITECTURE.md` §3.1:

    "our risk rules are not a Nautilus `RiskEngine` subclass: they are
    pure objects over our own `Order`/`Position`/`RiskLimit` types, which
    the integration layer wires into the engine's risk path. The rule is
    enforced inside the engine's non-bypassable event path without the
    rule itself knowing the engine exists."

`Order`, `Position`, and `RiskLimit` are exactly those three types, and
`RiskGate`/`RiskRule` are the pure evaluation this docstring promises --
engine-independent, with no `nautilus_trader` import anywhere in this
module (`integrations/nautilus/` remains the only package permitted one,
per §3.1 rule 2 and its own AST-based import guard). Wiring a `RiskGate`
into a real engine's event path is `integrations/nautilus/`'s own future
work, not this commit's.

**Builds directly on Commit 1's `StakingPolicy` rather than a parallel
notion of "a proposed bet":** `Order` wraps the exact `Prediction` and
`price` a `StakingPolicy.propose_stake` call was sized against, plus the
stake it proposed. `propose_and_dispose` is ADR-0004's own phrase
("staking proposes; risk disposes") as one direct call -- size via
`policy`, then submit to a `RiskGate` -- rather than two call sites a
caller has to remember to chain correctly every time.

**The one risk rule ROADMAP names for M12:** "Correlation rules must treat
multiple markets on the same fixture as correlated exposure, not
diversification." `FixtureCorrelationLimit` is that rule: it caps total
staked exposure to one fixture, summed across every market already open on
it, at `RiskLimit.max_fixture_exposure_fraction` of bankroll -- so a
Match Winner stake and an Over/Under stake on the same fixture are seen as
one pool of risk against one event, never as two independently-limited,
diversified positions. `positions_from_orders` builds that per-fixture
view from a sequence of already-approved `Order`s, which is what makes the
correlation visible to the rule at all (a per-market position list would
hide it).

**Risk disposes; it never proposes upward.** Every `RiskRule.max_allowed_stake`
returns the largest stake *that rule alone* would allow; `RiskGate.evaluate`
takes the minimum across every rule and the order's own originally
proposed stake, so a rule can only shrink or veto (stake `0`), never
enlarge what staking already proposed -- the same one-directional
constraint ADR-0004 states directly: "No policy -- including a custom
one -- can size its own way past a risk limit."

**`RiskRule` is a `runtime_checkable` `Protocol`**, the same pattern
`risk.staking.StakingPolicy` already establishes for pluggable, externally-
implementable domain interfaces (as opposed to the plain-`Callable`
swap point `pricing.expected_value.expected_values`' own `devig` argument
uses for a closed, first-party choice) -- `RiskGate` composes an arbitrary
sequence of rules exactly the way it would compose a caller-supplied
custom one.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, runtime_checkable

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import DecimalOdds
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.risk.staking import StakingPolicy

_ZERO = Decimal("0")


def _require_positive_bankroll(bankroll: Decimal) -> None:
    if bankroll <= _ZERO:
        raise DomainError(f"bankroll must be positive, got {bankroll}")


@dataclass(frozen=True, slots=True)
class Order:
    """A proposed stake on one prediction, at one price -- a
    `StakingPolicy.propose_stake` result, paired with the prediction and
    price it was sized against, before the risk gate has disposed of it."""

    prediction: Prediction
    price: DecimalOdds
    stake: Decimal

    def __post_init__(self) -> None:
        if self.stake < _ZERO:
            raise DomainError(f"stake must not be negative, got {self.stake}")


@dataclass(frozen=True, slots=True)
class Position:
    """Currently open exposure on one fixture, aggregated across every
    market already staked on it -- the unit `FixtureCorrelationLimit`
    reasons about, since same-fixture markets are one pool of risk, not
    independent positions (ROADMAP's own correlation rule)."""

    fixture_id: CanonicalId
    staked: Decimal

    def __post_init__(self) -> None:
        if self.staked < _ZERO:
            raise DomainError(f"staked must not be negative, got {self.staked}")


@dataclass(frozen=True, slots=True)
class RiskLimit:
    """The one risk limit M12 names: a cap on combined exposure to a
    single fixture, across every market, as a fraction of bankroll."""

    max_fixture_exposure_fraction: float

    def __post_init__(self) -> None:
        if not (0.0 < self.max_fixture_exposure_fraction <= 1.0):
            raise DomainError(
                "max_fixture_exposure_fraction must be in (0, 1], got "
                f"{self.max_fixture_exposure_fraction}"
            )


@runtime_checkable
class RiskRule(Protocol):
    """A pure function of (proposed order, open positions, bankroll) -> the
    largest stake this rule alone allows. Never negative; may exceed
    `order.stake` (no restriction from this rule) or be less (a cap) --
    never a veto by omission, always an explicit number `RiskGate` can
    take the minimum of alongside every other rule."""

    def max_allowed_stake(
        self, order: Order, *, positions: Sequence[Position], bankroll: Decimal
    ) -> Decimal:
        """The largest stake this rule alone would allow for `order`."""


@dataclass(frozen=True, slots=True)
class FixtureCorrelationLimit:
    """Caps total exposure to `order.prediction.fixture_id`, summed across
    `positions` already open on it plus `order` itself, at
    `limit.max_fixture_exposure_fraction` of bankroll."""

    limit: RiskLimit

    def max_allowed_stake(
        self, order: Order, *, positions: Sequence[Position], bankroll: Decimal
    ) -> Decimal:
        _require_positive_bankroll(bankroll)
        existing = sum(
            (
                position.staked
                for position in positions
                if position.fixture_id == order.prediction.fixture_id
            ),
            _ZERO,
        )
        cap = Decimal(str(self.limit.max_fixture_exposure_fraction)) * bankroll
        return max(_ZERO, cap - existing)


@dataclass(frozen=True, slots=True)
class RiskDecision:
    """The risk gate's disposition of one proposed order."""

    order: Order
    """The order at its originally proposed stake -- unchanged."""
    approved_stake: Decimal
    """What the gate actually allows staked. `<= order.stake`; never
    negative. `0` is a full veto."""
    reason: str | None
    """Which rule capped or vetoed the stake; `None` if approved unchanged."""

    @property
    def vetoed(self) -> bool:
        return self.approved_stake == _ZERO and self.order.stake > _ZERO

    @property
    def shrunk(self) -> bool:
        return _ZERO < self.approved_stake < self.order.stake


@dataclass(frozen=True, slots=True)
class RiskGate:
    """Every `Order` passes through every rule here; the gate allows only
    the most restrictive outcome across all of them -- no rule can be
    bypassed by another rule being more permissive, and none can propose a
    stake larger than staking itself already did (ADR-0004: "no policy...
    can size its own way past a risk limit", the same constraint applied
    to the gate's own rules)."""

    rules: tuple[RiskRule, ...]

    def evaluate(
        self, order: Order, *, positions: Sequence[Position], bankroll: Decimal
    ) -> RiskDecision:
        _require_positive_bankroll(bankroll)
        allowed = order.stake
        reason: str | None = None
        for rule in self.rules:
            rule_cap = rule.max_allowed_stake(order, positions=positions, bankroll=bankroll)
            if rule_cap < allowed:
                allowed = rule_cap
                reason = f"capped by {type(rule).__name__}"
        allowed = max(_ZERO, min(allowed, order.stake))
        return RiskDecision(order=order, approved_stake=allowed, reason=reason)


def positions_from_orders(orders: Sequence[Order]) -> tuple[Position, ...]:
    """Aggregate currently open exposure per fixture from a sequence of
    already-approved orders. Orders on the same fixture -- even across
    different markets -- collapse into one `Position`, which is what
    makes same-fixture correlation visible to `FixtureCorrelationLimit`
    at all; a per-market position list would hide it."""
    totals: dict[CanonicalId, Decimal] = {}
    for order in orders:
        fixture_id = order.prediction.fixture_id
        totals[fixture_id] = totals.get(fixture_id, _ZERO) + order.stake
    return tuple(Position(fixture_id=fid, staked=staked) for fid, staked in totals.items())


def propose_and_dispose(
    policy: StakingPolicy,
    evaluation: ExpectedValue,
    prediction: Prediction,
    *,
    gate: RiskGate,
    positions: Sequence[Position],
    bankroll: Decimal,
) -> RiskDecision:
    """ "Staking proposes; the risk gate disposes" (ADR-0004), as one call:
    size an `Order` via `policy`, then submit it to `gate`.

    Args:
        policy: Sizes the order (Commit 1).
        evaluation: The pricing evaluation `policy` sizes against.
        prediction: The prediction `evaluation` was computed for --
            `evaluation` carries no fixture/runner of its own.
        gate: Disposes of the proposed order.
        positions: Currently open exposure, e.g. from `positions_from_orders`.
        bankroll: Current bankroll.

    Returns:
        The gate's `RiskDecision`.
    """
    stake = policy.propose_stake(evaluation, bankroll=bankroll)
    order = Order(prediction=prediction, price=evaluation.price, stake=stake)
    return gate.evaluate(order, positions=positions, bankroll=bankroll)

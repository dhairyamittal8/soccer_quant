"""Stake sizing for paper bets. See the `kelly-sizing` skill.

Builds on `risk.staking.FractionalKelly` rather than re-implementing Kelly.
ArbForge adds only what a $100 paper bankroll needs: the 5% per-bet cap,
rounding down to the stake step, the minimum-bet filter, and arb leg sizing
that re-checks profit after rounding.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.risk.staking import FractionalKelly, full_kelly_fraction

_ZERO = Decimal("0")


def floor_to_step(amount: Decimal, step: Decimal) -> Decimal:
    """Largest multiple of `step` that is <= `amount` (never negative)."""
    if step <= _ZERO:
        raise ValueError("step must be positive")
    if amount <= _ZERO:
        return _ZERO
    return (amount / step).to_integral_value(rounding=ROUND_FLOOR) * step


@dataclass(frozen=True, slots=True)
class StakeDecision:
    stake: Decimal
    full_kelly_fraction: float
    kelly_stake: Decimal
    """Stake before the cap and rounding: `kelly_fraction * f* * bankroll`."""
    capped: bool
    reason: str


def size_ev_bet(
    evaluation: ExpectedValue, settings: ArbForgeSettings, *, bankroll: Decimal | None = None
) -> StakeDecision:
    """Size one +EV bet: 0.25 Kelly, capped at 5% of bankroll, floored to the
    stake step, and zeroed below the minimum bet. `bankroll` overrides
    `settings.bankroll` (a running bankroll in replays and simulations)."""
    bank = settings.bankroll if bankroll is None else bankroll
    f_star = full_kelly_fraction(evaluation)
    kelly = FractionalKelly(settings.kelly_fraction).propose_stake(evaluation, bankroll=bank)
    cap = Decimal(str(settings.max_bet_fraction)) * bank
    capped = kelly > cap
    stake = floor_to_step(min(kelly, cap), settings.stake_step)
    if f_star <= 0.0:
        return StakeDecision(_ZERO, f_star, kelly, capped, "no edge (Kelly <= 0)")
    if stake < settings.min_bet:
        return StakeDecision(
            _ZERO, f_star, kelly, capped, f"below min bet {settings.min_bet} after rounding"
        )
    return StakeDecision(stake, f_star, kelly, capped, "capped at 5%" if capped else "kelly")


@dataclass(frozen=True, slots=True)
class ArbStakes:
    prices: tuple[Decimal, ...]
    implied_sum: float
    """`S = sum(1/d_i)`. The market is an arb when S < 1."""
    theoretical_margin: float
    """`1/S - 1`: the guaranteed return on outlay before rounding."""
    stakes: tuple[Decimal, ...]
    outlay: Decimal
    worst_case_profit: Decimal
    alive: bool
    reason: str


def size_arb(prices: Sequence[Decimal], settings: ArbForgeSettings) -> ArbStakes:
    """Equal-payout arb stakes, floored to the stake step, with profit
    re-checked after rounding.

    Total outlay is bounded by `arb_max_fraction * bankroll`, and also so that
    no leg exceeds the 5% per-bet cap (CLAUDE.md rule 5).
    """
    if len(prices) < 2 or any(p <= 1 for p in prices):
        raise ValueError("an arb needs >= 2 decimal prices > 1")
    inverse = [Decimal(1) / p for p in prices]
    total_inverse = sum(inverse, _ZERO)
    implied_sum = float(total_inverse)
    margin = float(Decimal(1) / total_inverse - 1)
    prices_t = tuple(prices)
    if total_inverse >= 1:
        zeros = tuple(_ZERO for _ in prices)
        return ArbStakes(prices_t, implied_sum, margin, zeros, _ZERO, _ZERO, False, "not an arb")

    shares = [inv / total_inverse for inv in inverse]
    outlay_cap = Decimal(str(settings.arb_max_fraction)) * settings.bankroll
    leg_cap_outlay = settings.max_stake / max(shares)
    target = min(outlay_cap, leg_cap_outlay)
    stakes = tuple(floor_to_step(target * share, settings.stake_step) for share in shares)
    outlay = sum(stakes, _ZERO)
    worst = min(s * p for s, p in zip(stakes, prices, strict=True)) - outlay

    if any(s < settings.min_bet for s in stakes):
        reason, alive = "dead after rounding: a leg is below the min bet", False
    elif worst <= _ZERO:
        reason, alive = "dead after rounding: worst-case profit <= 0", False
    else:
        reason, alive = "alive", True
    return ArbStakes(prices_t, implied_sum, margin, stakes, outlay, worst, alive, reason)


def apply_fixture_cap(
    proposals: Sequence[tuple[str, Decimal]],
    *,
    open_exposure: dict[str, Decimal],
    settings: ArbForgeSettings,
) -> list[Decimal]:
    """Shrink (event_id, stake) proposals, taken in the given priority order,
    so the total per event (open ledger exposure included) stays within
    `max_fixture_fraction * bankroll`. Shrunk stakes are floored to the step,
    and any below the min bet become 0."""
    cap = Decimal(str(settings.max_fixture_fraction)) * settings.bankroll
    used = dict(open_exposure)
    out: list[Decimal] = []
    for event_id, stake in proposals:
        room = max(_ZERO, cap - used.get(event_id, _ZERO))
        allowed = floor_to_step(min(stake, room), settings.stake_step)
        if allowed < settings.min_bet:
            allowed = _ZERO
        used[event_id] = used.get(event_id, _ZERO) + allowed
        out.append(allowed)
    return out


__all__ = [
    "ArbStakes",
    "StakeDecision",
    "apply_fixture_cap",
    "floor_to_step",
    "size_arb",
    "size_ev_bet",
]

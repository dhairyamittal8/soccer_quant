"""Odds-format math ported (and corrected) from WagerBrain.

Origin: https://github.com/sedemmler/WagerBrain (MIT, Copyright (c) 2020
sedemmler), `odds.py`, `probs.py`, `utils.py`. See ADR-0016 for why this is
a port and not a dependency.

Ported, with these changes:

- Exact `Decimal`/`Fraction` arithmetic, with no rounding of implied
  probabilities. WagerBrain rounds them to 3 dp, which shifts arb stakes.
- American odds must satisfy |odds| >= 100. WagerBrain's `decimal_odds(int)`
  silently returns values in -99..99 unconverted.
- Margins (overround) work for any number of outcomes, not only 2 or 3.

Not ported:

- `basic_kelly_criterion`: its formula `(b*q - p)/b` is sign-flipped (Kelly
  is `(b*p - q)/b`). ArbForge sizes with `risk.staking.FractionalKelly`.
- Martingale-style systems (Fibonacci, Labouchère): they don't size by edge.
- The bundled US-sports data and the basketball scraper.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from fractions import Fraction

_HUNDRED = Decimal(100)
_ONE = Decimal(1)


def american_to_decimal(american: int | Decimal) -> Decimal:
    """+150 -> 2.50, -200 -> 1.50. |american| must be >= 100."""
    value = Decimal(american)
    if abs(value) < _HUNDRED:
        raise ValueError(f"American odds must satisfy |odds| >= 100, got {american}")
    if value > 0:
        return _ONE + value / _HUNDRED
    return _ONE + _HUNDRED / abs(value)


def decimal_to_american(decimal: Decimal) -> Decimal:
    """2.50 -> +150, 1.50 -> -200. Even money (2.00) maps to +100."""
    if decimal <= _ONE:
        raise ValueError(f"decimal odds must be > 1, got {decimal}")
    if decimal >= 2:
        return (decimal - _ONE) * _HUNDRED
    return -_HUNDRED / (decimal - _ONE)


def fractional_to_decimal(fractional: str | Fraction) -> Decimal:
    """'5/4' -> 2.25."""
    frac = Fraction(fractional)
    if frac <= 0:
        raise ValueError(f"fractional odds must be positive, got {fractional}")
    return _ONE + Decimal(frac.numerator) / Decimal(frac.denominator)


def decimal_to_fractional(decimal: Decimal) -> Fraction:
    """2.25 -> 5/4 (exact from the decimal's digits)."""
    if decimal <= _ONE:
        raise ValueError(f"decimal odds must be > 1, got {decimal}")
    return Fraction(decimal - _ONE)


def format_american(decimal: Decimal) -> str:
    """Display form: '+150', '-200' (rounded to the nearest integer)."""
    value = decimal_to_american(decimal).quantize(_ONE)
    return f"+{value}" if value > 0 else str(value)


def implied_probability(decimal: Decimal) -> float:
    """Raw implied probability `1/decimal`, including the book's margin. Unrounded."""
    if decimal <= _ONE:
        raise ValueError(f"decimal odds must be > 1, got {decimal}")
    return float(_ONE / decimal)


def overround(prices: Sequence[Decimal]) -> float:
    """`sum(1/d) - 1`: the bookmaker margin for one complete market (any
    number of outcomes). Negative means the prices cross into an arb."""
    if len(prices) < 2:
        raise ValueError("a market needs at least two outcomes")
    return float(sum((_ONE / p for p in prices), Decimal(0)) - _ONE)


def commission_adjusted(decimal: Decimal, commission: Decimal) -> Decimal:
    """Effective decimal odds after an exchange's commission on net winnings
    (`commission` as a fraction, e.g. 0.02 for 2%): `1 + (1-c)(d-1)`."""
    if not Decimal(0) <= commission < _ONE:
        raise ValueError(f"commission must be in [0, 1), got {commission}")
    return _ONE + (_ONE - commission) * (decimal - _ONE)


def commission_margin(prices: Sequence[Decimal], commission: Decimal) -> float:
    """Overround after commission on every outcome (WagerBrain's
    `bookmaker_commission`, generalised to n outcomes, with commission
    given as a fraction instead of a percentage)."""
    return overround([commission_adjusted(p, commission) for p in prices])


def parlay_decimal(prices: Sequence[Decimal]) -> Decimal:
    """Combined decimal odds of independent legs. Shown for information
    only: ArbForge never sizes parlays."""
    if not prices:
        raise ValueError("a parlay needs at least one leg")
    out = _ONE
    for p in prices:
        out *= p
    return out


__all__ = [
    "american_to_decimal",
    "commission_adjusted",
    "commission_margin",
    "decimal_to_american",
    "decimal_to_fractional",
    "format_american",
    "fractional_to_decimal",
    "implied_probability",
    "overround",
    "parlay_decimal",
]

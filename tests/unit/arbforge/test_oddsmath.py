"""`oddsmath` checked against WagerBrain's formulas.

WagerBrain is not installed (ADR-0016). Its correct formulas are restated
here as plain-float oracles, copied from `WagerBrain/odds.py`, `probs.py`,
and `utils.py`, and compared against our exact implementations. Its broken
Kelly is restated too, to pin down the bug we deliberately did not port.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from decimal import Decimal
from fractions import Fraction

import pytest

from soccer_quant.arbforge.oddsmath import (
    american_to_decimal,
    commission_adjusted,
    commission_margin,
    decimal_to_american,
    decimal_to_fractional,
    format_american,
    fractional_to_decimal,
    implied_probability,
    overround,
    parlay_decimal,
)
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.risk.staking import full_kelly_fraction

D = Decimal


# ---- WagerBrain oracles (verbatim formulas, plain floats) -----------------


def wb_decimal_odds_from_american(odds: int) -> float:
    if odds >= 100:
        return abs(1 + (odds / 100))
    if odds <= -101:
        return 100 / abs(odds) + 1
    return float(odds)  # WagerBrain's bug: -100..99 pass through unconverted


def wb_american_odds_from_decimal(odds: float) -> float:
    if odds > 2.0:
        return round((odds - 1) * 100, 0)
    return round(-100 / (odds - 1), 0)


def wb_bookmaker_commission(fav: float, dog: float, commish_pct: float, draw: float) -> float:
    fav = 1 + ((1 - (commish_pct / 100)) * (fav - 1))
    dog = 1 + ((1 - (commish_pct / 100)) * (dog - 1))
    draw = 1 + ((1 - (commish_pct / 100)) * (draw - 1))
    return (((1 / fav) * 100 + (1 / dog) * 100 + (1 / draw) * 100) - 100) / 100


def wb_basic_kelly_criterion(prob: float, decimal: float, kelly_size: float = 1) -> float:
    b = decimal - 1
    q = 1 - prob
    return ((b * q - prob) / b) * kelly_size


# ---------------------------------------------------------------------------


class TestConversions:
    @pytest.mark.parametrize(
        ("american", "decimal"),
        [(150, "2.5"), (-200, "1.5"), (100, "2"), (-110, "1.909090909090909090909090909")],
    )
    def test_american_to_decimal(self, american: int, decimal: str) -> None:
        assert american_to_decimal(american) == D(decimal)

    def test_matches_wagerbrain_oracle_over_valid_range(self) -> None:
        rng = random.Random(1)
        for _ in range(500):
            a = rng.choice([rng.randint(100, 2000), rng.randint(-2000, -101)])
            assert float(american_to_decimal(a)) == pytest.approx(wb_decimal_odds_from_american(a))
            d = american_to_decimal(a)
            assert float(decimal_to_american(d)) == pytest.approx(a)
            assert wb_american_odds_from_decimal(float(d)) == pytest.approx(a, abs=1)

    def test_rejects_the_range_wagerbrain_passes_through(self) -> None:
        assert wb_decimal_odds_from_american(50) == 50.0  # WagerBrain: wrong, silently
        with pytest.raises(ValueError, match=">= 100"):
            american_to_decimal(50)
        with pytest.raises(ValueError, match=">= 100"):
            american_to_decimal(-99)

    @pytest.mark.parametrize(("frac", "dec"), [("5/4", "2.25"), ("3/1", "4"), ("1/2", "1.5")])
    def test_fractional(self, frac: str, dec: str) -> None:
        assert fractional_to_decimal(frac) == D(dec)
        assert decimal_to_fractional(D(dec)) == Fraction(frac)

    @pytest.mark.parametrize(("dec", "text"), [("2.5", "+150"), ("1.5", "-200"), ("2.0", "+100")])
    def test_format_american(self, dec: str, text: str) -> None:
        assert format_american(D(dec)) == text

    @pytest.mark.parametrize(
        "call",
        [
            lambda: decimal_to_american(D("1.0")),
            lambda: decimal_to_fractional(D("0.9")),
            lambda: fractional_to_decimal("0/1"),
            lambda: implied_probability(D("1")),
            lambda: overround([D("2")]),
            lambda: commission_adjusted(D("2"), D("1")),
            lambda: parlay_decimal([]),
        ],
    )
    def test_invalid_inputs(self, call: Callable[[], object]) -> None:
        with pytest.raises(ValueError, match=r"must|needs"):
            call()


class TestMargins:
    def test_implied_probability_is_unrounded(self) -> None:
        # WagerBrain rounds to 3 dp: round(1/3, 3) == 0.333
        assert implied_probability(D("3")) == pytest.approx(1 / 3, abs=1e-15)
        assert implied_probability(D("3")) != round(1 / 3, 3)

    def test_overround_three_way_and_arb(self) -> None:
        assert overround([D("2.10"), D("3.50"), D("3.60")]) == pytest.approx(
            1 / 2.1 + 1 / 3.5 + 1 / 3.6 - 1
        )
        assert overround([D("2.10"), D("2.10")]) < 0

    def test_commission_margin_matches_wagerbrain(self) -> None:
        prices = [D("2.10"), D("3.50"), D("3.60")]
        ours = commission_margin(prices, D("0.02"))
        assert ours == pytest.approx(wb_bookmaker_commission(2.10, 3.60, 2.0, 3.50))
        assert ours > overround(prices)
        assert commission_adjusted(D("3"), D("0.05")) == D("2.90")

    def test_parlay(self) -> None:
        assert parlay_decimal([D("2"), D("1.5")]) == D("3.0")


class TestWagerBrainKellyBugIsNotPorted:
    """WagerBrain's `basic_kelly_criterion` is sign-flipped. Pin that, and pin
    that ArbForge's Kelly (`risk.staking.full_kelly_fraction`) is right."""

    def ev(self, p: float, d: str) -> ExpectedValue:
        return ExpectedValue(p, p, D(d), p * float(D(d)) - 1, 0.0)

    def test_wagerbrain_stakes_on_negative_ev_and_skips_positive(self) -> None:
        # +EV: p=0.6 at 2.0 (EV +20%). Correct Kelly = 0.2.
        assert wb_basic_kelly_criterion(0.6, 2.0) == pytest.approx(-0.2)
        assert full_kelly_fraction(self.ev(0.6, "2.0")) == pytest.approx(0.2)
        # -EV: p=0.4 at 2.0 (EV -20%). Correct Kelly = 0, but WagerBrain says bet 20%.
        assert wb_basic_kelly_criterion(0.4, 2.0) == pytest.approx(0.2)
        assert full_kelly_fraction(self.ev(0.4, "2.0")) == 0.0

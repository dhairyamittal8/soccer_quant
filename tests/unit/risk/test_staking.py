"""Tests for soccer_quant.risk.staking."""

from __future__ import annotations

from decimal import Decimal

import pytest

from soccer_quant.config.settings import StakingSettings
from soccer_quant.core.exceptions import DomainError
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.risk.staking import (
    FlatStaking,
    FractionalKelly,
    FullKelly,
    StakingPolicy,
    default_policy,
)


def _evaluation(*, model_probability: float, price: str) -> ExpectedValue:
    """A one-off `ExpectedValue`, computed the same way `expected_values`
    itself would from a raw price and a model's own probability."""
    p = Decimal(price)
    return ExpectedValue(
        model_probability=model_probability,
        market_probability=1.0 / float(p),  # not exercised by staking math
        price=p,
        expected_value=model_probability * float(p) - 1.0,
        edge=0.0,  # not exercised by staking math
    )


class TestFullKelly:
    def test_a_positive_edge_proposes_a_positive_fraction_of_bankroll(self) -> None:
        # p=0.6, price=2.0 -> f* = 0.6 - 0.4/1.0 = 0.2
        evaluation = _evaluation(model_probability=0.6, price="2.0")

        stake = FullKelly().propose_stake(evaluation, bankroll=Decimal("1000"))

        assert stake == pytest.approx(Decimal("200"), abs=Decimal("0.01"))

    def test_matches_the_classic_kelly_formula_directly(self) -> None:
        # p=0.55, price=2.5 -> f* = p - (1-p)/(price-1)
        p, price = 0.55, Decimal("2.5")
        expected_fraction = p - (1 - p) / (float(price) - 1.0)
        evaluation = _evaluation(model_probability=p, price=str(price))

        stake = FullKelly().propose_stake(evaluation, bankroll=Decimal("1000"))

        assert float(stake) == pytest.approx(expected_fraction * 1000, rel=1e-9)

    def test_zero_edge_proposes_no_stake(self) -> None:
        # p=0.5, price=2.0 -> EV = 0.5*2.0 - 1 = 0 exactly.
        evaluation = _evaluation(model_probability=0.5, price="2.0")

        stake = FullKelly().propose_stake(evaluation, bankroll=Decimal("1000"))

        assert stake == Decimal("0")

    def test_negative_edge_proposes_no_stake_not_a_negative_one(self) -> None:
        # p=0.3, price=2.0 -> EV = -0.4, f* would be negative unclamped.
        evaluation = _evaluation(model_probability=0.3, price="2.0")

        stake = FullKelly().propose_stake(evaluation, bankroll=Decimal("1000"))

        assert stake == Decimal("0")

    def test_a_near_certain_edge_never_proposes_more_than_the_full_bankroll(self) -> None:
        # p=0.99, price=1.02 -> a large edge relative to a thin payout.
        evaluation = _evaluation(model_probability=0.99, price="1.02")

        stake = FullKelly().propose_stake(evaluation, bankroll=Decimal("1000"))

        assert stake <= Decimal("1000")

    def test_a_non_positive_bankroll_is_rejected(self) -> None:
        evaluation = _evaluation(model_probability=0.6, price="2.0")

        with pytest.raises(DomainError):
            FullKelly().propose_stake(evaluation, bankroll=Decimal("0"))

    def test_satisfies_the_staking_policy_protocol(self) -> None:
        assert isinstance(FullKelly(), StakingPolicy)


class TestFractionalKelly:
    def test_scales_full_kelly_by_the_configured_fraction(self) -> None:
        evaluation = _evaluation(model_probability=0.6, price="2.0")
        full = FullKelly().propose_stake(evaluation, bankroll=Decimal("1000"))

        quarter = FractionalKelly(fraction=0.25).propose_stake(evaluation, bankroll=Decimal("1000"))

        assert float(quarter) == pytest.approx(float(full) * 0.25, rel=1e-9)

    def test_a_fraction_of_zero_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            FractionalKelly(fraction=0.0)

    def test_a_fraction_above_one_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            FractionalKelly(fraction=1.5)

    def test_a_negative_fraction_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            FractionalKelly(fraction=-0.25)

    def test_a_fraction_of_one_is_equivalent_to_full_kelly(self) -> None:
        evaluation = _evaluation(model_probability=0.6, price="2.0")

        full = FullKelly().propose_stake(evaluation, bankroll=Decimal("1000"))
        fractional = FractionalKelly(fraction=1.0).propose_stake(
            evaluation, bankroll=Decimal("1000")
        )

        assert fractional == full

    def test_satisfies_the_staking_policy_protocol(self) -> None:
        assert isinstance(FractionalKelly(fraction=0.25), StakingPolicy)


class TestFlatStaking:
    def test_stakes_a_fixed_fraction_of_bankroll_regardless_of_edge(self) -> None:
        policy = FlatStaking(fraction=Decimal("0.02"))
        big_edge = _evaluation(model_probability=0.9, price="3.0")
        small_edge = _evaluation(model_probability=0.51, price="2.0")

        assert policy.propose_stake(big_edge, bankroll=Decimal("1000")) == Decimal("20")
        assert policy.propose_stake(small_edge, bankroll=Decimal("1000")) == Decimal("20")

    def test_stakes_flat_even_against_a_negative_edge(self) -> None:
        policy = FlatStaking(fraction=Decimal("0.02"))
        losing_edge = _evaluation(model_probability=0.1, price="2.0")

        assert policy.propose_stake(losing_edge, bankroll=Decimal("1000")) == Decimal("20")

    def test_a_fraction_of_zero_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            FlatStaking(fraction=Decimal("0"))

    def test_a_fraction_above_one_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            FlatStaking(fraction=Decimal("1.01"))

    def test_a_non_positive_bankroll_is_rejected(self) -> None:
        policy = FlatStaking(fraction=Decimal("0.02"))
        evaluation = _evaluation(model_probability=0.6, price="2.0")

        with pytest.raises(DomainError):
            policy.propose_stake(evaluation, bankroll=Decimal("-1"))

    def test_satisfies_the_staking_policy_protocol(self) -> None:
        assert isinstance(FlatStaking(fraction=Decimal("0.02")), StakingPolicy)


class TestDefaultPolicy:
    def test_resolves_a_fractional_kelly_at_the_configured_fraction(self) -> None:
        policy = default_policy(StakingSettings(kelly_fraction=0.1))

        assert isinstance(policy, FractionalKelly)
        assert policy.fraction == 0.1

    def test_defaults_to_twenty_five_percent_kelly_per_adr_0004(self) -> None:
        policy = default_policy(StakingSettings())

        assert policy.fraction == 0.25


class TestCustomPolicy:
    def test_an_arbitrary_object_implementing_propose_stake_satisfies_the_protocol(self) -> None:
        class AlwaysBetTenPercent:
            def propose_stake(self, evaluation: ExpectedValue, *, bankroll: Decimal) -> Decimal:
                del evaluation
                return bankroll * Decimal("0.1")

        custom = AlwaysBetTenPercent()

        assert isinstance(custom, StakingPolicy)
        evaluation = _evaluation(model_probability=0.6, price="2.0")
        assert custom.propose_stake(evaluation, bankroll=Decimal("1000")) == Decimal("100")

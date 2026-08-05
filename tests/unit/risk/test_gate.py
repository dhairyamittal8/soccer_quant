"""Tests for soccer_quant.risk.gate."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import (
    BothTeamsToScoreRunner,
    BothTeamsToScoreSelection,
    MatchWinnerRunner,
    MatchWinnerSelection,
    Runner,
)
from soccer_quant.core.predictions import Prediction
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.risk.gate import (
    FixtureCorrelationLimit,
    Order,
    Position,
    RiskGate,
    RiskLimit,
    RiskRule,
    positions_from_orders,
    propose_and_dispose,
)
from soccer_quant.risk.staking import FlatStaking, FullKelly

PREDICTION_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
FIXTURE_A = derive_canonical_id(EntityType.FIXTURE, "fx-a")
FIXTURE_B = derive_canonical_id(EntityType.FIXTURE, "fx-b")


def _prediction(fixture_id: CanonicalId, runner: Runner, *, probability: float = 0.6) -> Prediction:
    return Prediction(
        fixture_id=fixture_id,
        runner=runner,
        model_version="test-v1",
        prediction_timestamp=PREDICTION_TIME,
        predicted_probability=probability,
        confidence=0.8,
        feature_set="elo_ratings",
        feature_set_version="v1",
    )


def _order(fixture_id: CanonicalId, runner: Runner, stake: str, *, price: str = "2.0") -> Order:
    return Order(
        prediction=_prediction(fixture_id, runner), price=Decimal(price), stake=Decimal(stake)
    )


def _evaluation(*, model_probability: float, price: str) -> ExpectedValue:
    p = Decimal(price)
    return ExpectedValue(
        model_probability=model_probability,
        market_probability=1.0 / float(p),
        price=p,
        expected_value=model_probability * float(p) - 1.0,
        edge=0.0,
    )


class TestOrder:
    def test_a_negative_stake_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            Order(
                prediction=_prediction(
                    FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
                ),
                price=Decimal("2.0"),
                stake=Decimal("-1"),
            )

    def test_a_zero_stake_is_allowed(self) -> None:
        order = Order(
            prediction=_prediction(
                FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
            ),
            price=Decimal("2.0"),
            stake=Decimal("0"),
        )
        assert order.stake == Decimal("0")


class TestPosition:
    def test_a_negative_staked_amount_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            Position(fixture_id=FIXTURE_A, staked=Decimal("-1"))


class TestRiskLimit:
    def test_zero_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            RiskLimit(max_fixture_exposure_fraction=0.0)

    def test_above_one_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            RiskLimit(max_fixture_exposure_fraction=1.5)

    def test_one_is_allowed(self) -> None:
        RiskLimit(max_fixture_exposure_fraction=1.0)


class TestFixtureCorrelationLimit:
    def test_a_fresh_fixture_with_no_open_positions_is_unconstrained_up_to_the_cap(self) -> None:
        rule = FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5))
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "400")

        allowed = rule.max_allowed_stake(order, positions=(), bankroll=Decimal("1000"))

        assert allowed == Decimal("500")

    def test_existing_exposure_on_the_same_fixture_reduces_headroom(self) -> None:
        rule = FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5))
        order = _order(
            FIXTURE_A, BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.YES), "400"
        )
        positions = (Position(fixture_id=FIXTURE_A, staked=Decimal("300")),)

        allowed = rule.max_allowed_stake(order, positions=positions, bankroll=Decimal("1000"))

        # Cap is 500; 300 already staked -> 200 headroom left.
        assert allowed == Decimal("200")

    def test_exposure_on_a_different_fixture_does_not_reduce_headroom(self) -> None:
        rule = FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5))
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "400")
        positions = (Position(fixture_id=FIXTURE_B, staked=Decimal("900")),)

        allowed = rule.max_allowed_stake(order, positions=positions, bankroll=Decimal("1000"))

        assert allowed == Decimal("500")

    def test_headroom_never_goes_negative(self) -> None:
        rule = FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.1))
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "50")
        positions = (Position(fixture_id=FIXTURE_A, staked=Decimal("999")),)

        allowed = rule.max_allowed_stake(order, positions=positions, bankroll=Decimal("1000"))

        assert allowed == Decimal("0")

    def test_a_non_positive_bankroll_is_rejected(self) -> None:
        rule = FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5))
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "50")

        with pytest.raises(DomainError):
            rule.max_allowed_stake(order, positions=(), bankroll=Decimal("0"))

    def test_satisfies_the_risk_rule_protocol(self) -> None:
        rule = FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5))
        assert isinstance(rule, RiskRule)


class TestRiskGate:
    def test_an_order_within_every_rules_limit_is_approved_unchanged(self) -> None:
        gate = RiskGate(
            rules=(FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5)),)
        )
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "100")

        decision = gate.evaluate(order, positions=(), bankroll=Decimal("1000"))

        assert decision.approved_stake == Decimal("100")
        assert decision.shrunk is False
        assert decision.vetoed is False
        assert decision.reason is None

    def test_an_order_exceeding_a_rule_is_shrunk(self) -> None:
        gate = RiskGate(
            rules=(FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.3)),)
        )
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "500")

        decision = gate.evaluate(order, positions=(), bankroll=Decimal("1000"))

        assert decision.approved_stake == Decimal("300")
        assert decision.shrunk is True
        assert decision.vetoed is False
        assert decision.reason is not None

    def test_correlated_exposure_across_two_markets_on_one_fixture_is_capped_as_one_pool(
        self,
    ) -> None:
        """ROADMAP's own correlation rule: same-fixture multi-market
        exposure is correlated, not diversification."""
        gate = RiskGate(
            rules=(FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5)),)
        )
        bankroll = Decimal("1000")

        # A Match Winner bet already open on fx-a for 400 (within the 500 cap).
        existing = (Position(fixture_id=FIXTURE_A, staked=Decimal("400")),)

        # A NEW Both Teams To Score bet on the SAME fixture proposes another 400.
        new_order = _order(
            FIXTURE_A, BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.YES), "400"
        )

        decision = gate.evaluate(new_order, positions=existing, bankroll=bankroll)

        # Combined exposure would be 800 against a 500 cap -- capped to the
        # 100 of headroom left, not treated as two independent 400 stakes.
        assert decision.approved_stake == Decimal("100")
        assert decision.shrunk is True

    def test_no_open_positions_on_other_fixtures_are_unaffected_by_the_correlation_rule(
        self,
    ) -> None:
        gate = RiskGate(
            rules=(FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5)),)
        )
        existing = (Position(fixture_id=FIXTURE_B, staked=Decimal("900")),)
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "400")

        decision = gate.evaluate(order, positions=existing, bankroll=Decimal("1000"))

        assert decision.approved_stake == Decimal("400")
        assert decision.shrunk is False

    def test_a_fully_saturated_fixture_vetoes_a_new_order(self) -> None:
        gate = RiskGate(
            rules=(FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5)),)
        )
        existing = (Position(fixture_id=FIXTURE_A, staked=Decimal("500")),)
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "100")

        decision = gate.evaluate(order, positions=existing, bankroll=Decimal("1000"))

        assert decision.approved_stake == Decimal("0")
        assert decision.vetoed is True

    def test_a_zero_stake_order_is_never_reported_as_vetoed(self) -> None:
        gate = RiskGate(
            rules=(FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5)),)
        )
        existing = (Position(fixture_id=FIXTURE_A, staked=Decimal("500")),)
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "0")

        decision = gate.evaluate(order, positions=existing, bankroll=Decimal("1000"))

        assert decision.approved_stake == Decimal("0")
        assert decision.vetoed is False

    def test_multiple_rules_apply_the_most_restrictive_one(self) -> None:
        loose = FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.9))
        strict = FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.2))
        gate = RiskGate(rules=(loose, strict))
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "500")

        decision = gate.evaluate(order, positions=(), bankroll=Decimal("1000"))

        assert decision.approved_stake == Decimal("200")

    def test_no_rules_approves_the_order_unchanged(self) -> None:
        gate = RiskGate(rules=())
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "500")

        decision = gate.evaluate(order, positions=(), bankroll=Decimal("1000"))

        assert decision.approved_stake == Decimal("500")

    def test_a_non_positive_bankroll_is_rejected(self) -> None:
        gate = RiskGate(rules=())
        order = _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "500")

        with pytest.raises(DomainError):
            gate.evaluate(order, positions=(), bankroll=Decimal("0"))


class TestPositionsFromOrders:
    def test_aggregates_stake_per_fixture_across_markets(self) -> None:
        orders = [
            _order(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "100"),
            _order(
                FIXTURE_A, BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.YES), "50"
            ),
            _order(FIXTURE_B, MatchWinnerRunner(selection=MatchWinnerSelection.AWAY), "200"),
        ]

        positions = {p.fixture_id: p.staked for p in positions_from_orders(orders)}

        assert positions[FIXTURE_A] == Decimal("150")
        assert positions[FIXTURE_B] == Decimal("200")

    def test_empty_orders_yields_empty_positions(self) -> None:
        assert positions_from_orders([]) == ()


class TestProposeAndDispose:
    def test_chains_staking_and_the_risk_gate_in_one_call(self) -> None:
        gate = RiskGate(
            rules=(FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.5)),)
        )
        prediction = _prediction(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME))
        evaluation = _evaluation(model_probability=0.6, price="2.0")

        decision = propose_and_dispose(
            FullKelly(),
            evaluation,
            prediction,
            gate=gate,
            positions=(),
            bankroll=Decimal("1000"),
        )

        # FullKelly on p=0.6, price=2.0 -> f*=0.2 -> stake=200, well within
        # the 500 cap -- approved unchanged (float-derived Kelly fraction,
        # so compared approximately rather than exactly).
        assert decision.approved_stake == pytest.approx(Decimal("200"))
        assert decision.order.prediction is prediction

    def test_the_gate_can_still_shrink_what_staking_proposed(self) -> None:
        gate = RiskGate(
            rules=(FixtureCorrelationLimit(RiskLimit(max_fixture_exposure_fraction=0.05)),)
        )
        prediction = _prediction(FIXTURE_A, MatchWinnerRunner(selection=MatchWinnerSelection.HOME))
        evaluation = _evaluation(model_probability=0.6, price="2.0")

        decision = propose_and_dispose(
            FlatStaking(fraction=Decimal("0.5")),
            evaluation,
            prediction,
            gate=gate,
            positions=(),
            bankroll=Decimal("1000"),
        )

        assert decision.order.stake == Decimal("500")
        assert decision.approved_stake == Decimal("50")
        assert decision.shrunk is True

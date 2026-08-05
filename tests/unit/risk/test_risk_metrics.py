"""Tests for soccer_quant.risk.metrics."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.pricing.settlement import SettledBet
from soccer_quant.risk.metrics import (
    conditional_value_at_risk,
    equity_curve_from_settled_bets,
    maximum_drawdown,
    portfolio_risk_metrics,
    returns_from_bankroll_paths,
    returns_from_settled_bets,
    sharpe_ratio,
    sortino_ratio,
    value_at_risk,
)
from soccer_quant.risk.simulation import BankrollPath

PREDICTION_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _prediction(fixture_name: str, probability: float = 0.5) -> Prediction:
    return Prediction(
        fixture_id=derive_canonical_id(EntityType.FIXTURE, fixture_name),
        runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
        model_version="test-v1",
        prediction_timestamp=PREDICTION_TIME,
        predicted_probability=probability,
        confidence=0.8,
        feature_set="elo_ratings",
        feature_set_version="v1",
    )


def _settled_bet(fixture_name: str, *, price: str, stake: str, won: bool) -> SettledBet:
    p = Decimal(price)
    s = Decimal(stake)
    gross_return = s * p if won else Decimal("0")
    return SettledBet(
        prediction=_prediction(fixture_name),
        price=p,
        stake=s,
        won=won,
        gross_return=gross_return,
        profit=gross_return - s,
    )


class TestSharpeRatio:
    def test_matches_mean_over_sample_stdev(self) -> None:
        returns = [0.1, -0.05, 0.2, 0.0, 0.15]
        assert sharpe_ratio(returns) == pytest.approx(
            (sum(returns) / len(returns))
            / (
                (sum((r - sum(returns) / len(returns)) ** 2 for r in returns) / (len(returns) - 1))
                ** 0.5
            )
        )

    def test_risk_free_rate_shifts_the_numerator(self) -> None:
        returns = [0.1, 0.2, 0.0, -0.1]
        assert sharpe_ratio(returns, risk_free_rate=0.05) < sharpe_ratio(
            returns, risk_free_rate=0.0
        )

    def test_a_single_return_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            sharpe_ratio([0.1])

    def test_an_empty_sequence_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            sharpe_ratio([])


class TestSortinoRatio:
    def test_only_downside_returns_contribute_to_the_denominator(self) -> None:
        all_upside = [0.1, 0.2, 0.15, 0.05]
        assert sortino_ratio(all_upside) == math.inf

    def test_a_mixed_series_gives_a_finite_ratio(self) -> None:
        returns = [0.1, -0.1, 0.2, -0.05]
        result = sortino_ratio(returns)
        assert math.isfinite(result)

    def test_larger_downside_deviation_lowers_the_ratio(self) -> None:
        mild = [0.1, -0.01, 0.1, -0.01]
        severe = [0.1, -0.5, 0.1, -0.5]
        assert sortino_ratio(mild) > sortino_ratio(severe)

    def test_a_single_return_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            sortino_ratio([0.1])


class TestMaximumDrawdown:
    def test_a_monotonically_increasing_curve_has_zero_drawdown(self) -> None:
        curve = [Decimal("1000"), Decimal("1100"), Decimal("1200")]
        assert maximum_drawdown(curve) == 0.0

    def test_computes_the_largest_peak_to_trough_decline(self) -> None:
        curve = [Decimal("1000"), Decimal("2000"), Decimal("1000"), Decimal("1500")]
        # Peak 2000 -> trough 1000 -> 50% drawdown.
        assert maximum_drawdown(curve) == pytest.approx(0.5)

    def test_a_recovery_after_the_worst_drawdown_does_not_shrink_it(self) -> None:
        curve = [Decimal("1000"), Decimal("500"), Decimal("2000"), Decimal("1900")]
        # Worst: 1000 -> 500 (50%); the later 2000 -> 1900 (5%) is milder.
        assert maximum_drawdown(curve) == pytest.approx(0.5)

    def test_total_ruin_is_a_full_drawdown_and_is_not_rejected(self) -> None:
        curve = [Decimal("1000"), Decimal("500"), Decimal("0")]
        assert maximum_drawdown(curve) == pytest.approx(1.0)

    def test_an_empty_curve_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            maximum_drawdown([])

    def test_a_non_positive_starting_value_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            maximum_drawdown([Decimal("0"), Decimal("100")])

    def test_a_negative_value_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            maximum_drawdown([Decimal("1000"), Decimal("-1")])


class TestValueAtRiskAndConditionalValueAtRisk:
    def test_var_is_the_negated_lower_tail_quantile(self) -> None:
        returns = [-0.20, -0.10, -0.05, 0.0, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30]
        # 90% confidence -> 10th percentile of 10 sorted values, index 0.9
        # into a 0-9 range -> interpolated between -0.20 and -0.10.
        var = value_at_risk(returns, confidence=0.9)
        assert var == pytest.approx(0.11)

    def test_cvar_is_at_least_as_large_as_var(self) -> None:
        returns = [-0.30, -0.20, -0.10, 0.0, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30]
        var = value_at_risk(returns, confidence=0.9)
        cvar = conditional_value_at_risk(returns, confidence=0.9)
        assert cvar >= var

    def test_a_higher_confidence_gives_a_larger_or_equal_var(self) -> None:
        returns = [-0.30, -0.20, -0.10, 0.0, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30]
        assert value_at_risk(returns, confidence=0.99) >= value_at_risk(returns, confidence=0.9)

    def test_confidence_at_or_above_one_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            value_at_risk([0.1, 0.2], confidence=1.0)

    def test_confidence_at_or_below_zero_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            value_at_risk([0.1, 0.2], confidence=0.0)

    def test_an_empty_sequence_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            value_at_risk([])
        with pytest.raises(DomainError):
            conditional_value_at_risk([])

    def test_a_single_value_is_its_own_var_and_cvar(self) -> None:
        assert value_at_risk([-0.1]) == pytest.approx(0.1)
        assert conditional_value_at_risk([-0.1]) == pytest.approx(0.1)

    def test_var_lands_exactly_on_an_order_statistic_without_interpolating(self) -> None:
        # n=3, confidence=0.5 -> q=0.5, position = 0.5*(3-1) = 1.0 exactly
        # -> the middle value, no interpolation between neighbours needed.
        returns = [-0.3, -0.1, 0.2]
        assert value_at_risk(returns, confidence=0.5) == pytest.approx(0.1)


class TestReturnsFromSettledBets:
    def test_computes_roi_per_bet(self) -> None:
        bets = [
            _settled_bet("fx-1", price="2.0", stake="10", won=True),  # profit=10, roi=1.0
            _settled_bet("fx-2", price="2.0", stake="10", won=False),  # profit=-10, roi=-1.0
        ]

        assert returns_from_settled_bets(bets) == pytest.approx((1.0, -1.0))

    def test_empty_input_yields_empty_output(self) -> None:
        assert returns_from_settled_bets([]) == ()


class TestEquityCurveFromSettledBets:
    def test_accumulates_profit_onto_the_initial_bankroll(self) -> None:
        bets = [
            _settled_bet("fx-1", price="2.0", stake="10", won=True),  # +10
            _settled_bet("fx-2", price="2.0", stake="10", won=False),  # -10
        ]

        curve = equity_curve_from_settled_bets(bets, initial_bankroll=Decimal("1000"))

        assert curve == (Decimal("1000"), Decimal("1010"), Decimal("1000"))

    def test_empty_bets_yields_just_the_initial_bankroll(self) -> None:
        curve = equity_curve_from_settled_bets([], initial_bankroll=Decimal("1000"))
        assert curve == (Decimal("1000"),)


class TestReturnsFromBankrollPaths:
    def test_computes_roi_per_path(self) -> None:
        paths = [
            BankrollPath(
                bankroll_history=(Decimal("1000"), Decimal("1200")), ruined=False, ruin_index=None
            ),
            BankrollPath(
                bankroll_history=(Decimal("1000"), Decimal("500")), ruined=False, ruin_index=None
            ),
        ]

        returns = returns_from_bankroll_paths(paths, initial_bankroll=Decimal("1000"))

        assert returns == pytest.approx((0.2, -0.5))

    def test_empty_paths_yields_empty_output(self) -> None:
        assert returns_from_bankroll_paths([], initial_bankroll=Decimal("1000")) == ()


class TestPortfolioRiskMetrics:
    def test_bundles_all_five_metrics_from_one_settled_sequence(self) -> None:
        bets = [
            _settled_bet("fx-1", price="2.0", stake="10", won=True),
            _settled_bet("fx-2", price="2.2", stake="10", won=False),
            _settled_bet("fx-3", price="1.8", stake="10", won=True),
            _settled_bet("fx-4", price="2.5", stake="10", won=False),
        ]

        metrics = portfolio_risk_metrics(bets, initial_bankroll=Decimal("1000"))

        returns = returns_from_settled_bets(bets)
        curve = equity_curve_from_settled_bets(bets, initial_bankroll=Decimal("1000"))
        assert metrics.sharpe_ratio == pytest.approx(sharpe_ratio(returns))
        assert metrics.sortino_ratio == pytest.approx(sortino_ratio(returns))
        assert metrics.maximum_drawdown == pytest.approx(maximum_drawdown(curve))
        assert metrics.value_at_risk == pytest.approx(value_at_risk(returns))
        assert metrics.conditional_value_at_risk == pytest.approx(
            conditional_value_at_risk(returns)
        )

    def test_fewer_than_two_settled_bets_is_rejected(self) -> None:
        bets = [_settled_bet("fx-1", price="2.0", stake="10", won=True)]

        with pytest.raises(DomainError):
            portfolio_risk_metrics(bets, initial_bankroll=Decimal("1000"))

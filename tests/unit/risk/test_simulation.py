"""Tests for soccer_quant.risk.simulation."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.pricing.settlement import SettledBet
from soccer_quant.risk.simulation import (
    evaluations_from_settled_bets,
    monte_carlo_bankroll_simulation,
    replay_bankroll,
    risk_of_ruin,
)
from soccer_quant.risk.staking import FlatStaking, FractionalKelly, FullKelly

PREDICTION_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _evaluation(*, model_probability: float, price: str) -> ExpectedValue:
    p = Decimal(price)
    return ExpectedValue(
        model_probability=model_probability,
        market_probability=1.0 / float(p),
        price=p,
        expected_value=model_probability * float(p) - 1.0,
        edge=0.0,
    )


def _prediction(fixture_name: str, probability: float) -> Prediction:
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


def _settled_bet(
    fixture_name: str, *, model_probability: float, price: str, won: bool, stake: str = "10"
) -> SettledBet:
    p = Decimal(price)
    s = Decimal(stake)
    gross_return = s * p if won else Decimal("0")
    return SettledBet(
        prediction=_prediction(fixture_name, model_probability),
        price=p,
        stake=s,
        won=won,
        gross_return=gross_return,
        profit=gross_return - s,
    )


class TestEvaluationsFromSettledBets:
    def test_extracts_model_probability_and_price(self) -> None:
        bets = [_settled_bet("fx-1", model_probability=0.6, price="2.0", won=True)]

        (evaluation,) = evaluations_from_settled_bets(bets)

        assert evaluation.model_probability == 0.6
        assert evaluation.price == Decimal("2.0")

    def test_expected_value_matches_the_standard_formula(self) -> None:
        bets = [_settled_bet("fx-1", model_probability=0.6, price="2.5", won=False)]

        (evaluation,) = evaluations_from_settled_bets(bets)

        assert evaluation.expected_value == pytest.approx(0.6 * 2.5 - 1.0)

    def test_market_probability_is_the_raw_implied_probability(self) -> None:
        bets = [_settled_bet("fx-1", model_probability=0.6, price="4.0", won=True)]

        (evaluation,) = evaluations_from_settled_bets(bets)

        assert evaluation.market_probability == pytest.approx(0.25)

    def test_preserves_order_across_multiple_bets(self) -> None:
        bets = [
            _settled_bet("fx-1", model_probability=0.5, price="2.0", won=True),
            _settled_bet("fx-2", model_probability=0.7, price="1.5", won=False),
        ]

        evaluations = evaluations_from_settled_bets(bets)

        assert [e.model_probability for e in evaluations] == [0.5, 0.7]

    def test_empty_input_yields_empty_output(self) -> None:
        assert evaluations_from_settled_bets([]) == ()


class TestReplayBankroll:
    def test_a_winning_bet_increases_the_bankroll(self) -> None:
        bets = [_settled_bet("fx-1", model_probability=0.6, price="2.0", won=True)]

        path = replay_bankroll(
            bets, FlatStaking(fraction=Decimal("0.1")), initial_bankroll=Decimal("1000")
        )

        # Stake = 100, won at 2.0 -> +100 profit.
        assert path.final_bankroll == Decimal("1100")
        assert path.ruined is False
        assert path.bankroll_history == (Decimal("1000"), Decimal("1100"))

    def test_a_losing_bet_decreases_the_bankroll(self) -> None:
        bets = [_settled_bet("fx-1", model_probability=0.6, price="2.0", won=False)]

        path = replay_bankroll(
            bets, FlatStaking(fraction=Decimal("0.1")), initial_bankroll=Decimal("1000")
        )

        assert path.final_bankroll == Decimal("900")

    def test_resizes_under_the_given_policy_ignoring_the_original_settled_stake(self) -> None:
        # The bet originally settled at stake=10, but replay must re-size
        # under the policy passed in, not reuse that historical stake.
        bets = [_settled_bet("fx-1", model_probability=0.6, price="2.0", won=True, stake="10")]

        path = replay_bankroll(
            bets, FlatStaking(fraction=Decimal("0.5")), initial_bankroll=Decimal("1000")
        )

        # Stake = 500 (50% of bankroll), won at 2.0 -> +500.
        assert path.final_bankroll == Decimal("1500")

    def test_reuses_the_bets_real_historical_outcome(self) -> None:
        # A model that liked this bet (p=0.9) but it lost in reality.
        bets = [_settled_bet("fx-1", model_probability=0.9, price="2.0", won=False)]

        path = replay_bankroll(bets, FullKelly(), initial_bankroll=Decimal("1000"))

        assert path.final_bankroll < Decimal("1000")

    def test_a_full_stake_loss_ruins_the_path_and_stops_early(self) -> None:
        bets = [
            _settled_bet("fx-1", model_probability=0.6, price="2.0", won=False),
            _settled_bet("fx-2", model_probability=0.6, price="2.0", won=True),
        ]

        path = replay_bankroll(
            bets, FlatStaking(fraction=Decimal("1")), initial_bankroll=Decimal("1000")
        )

        assert path.ruined is True
        assert path.ruin_index == 0
        assert path.final_bankroll == Decimal("0")
        # Stopped after the ruinous first bet; the second was never played.
        assert path.bankroll_history == (Decimal("1000"), Decimal("0"))

    def test_an_empty_bet_sequence_yields_just_the_initial_bankroll(self) -> None:
        path = replay_bankroll(
            [], FlatStaking(fraction=Decimal("0.1")), initial_bankroll=Decimal("1000")
        )

        assert path.bankroll_history == (Decimal("1000"),)
        assert path.ruined is False
        assert path.ruin_index is None

    def test_comparing_policies_on_the_same_bet_sequence(self) -> None:
        """ADR-0004: "backtests should report results across policies... on
        the same bet sequence"."""
        bets = [
            _settled_bet("fx-1", model_probability=0.6, price="2.0", won=True),
            _settled_bet("fx-2", model_probability=0.55, price="2.2", won=True),
            _settled_bet("fx-3", model_probability=0.4, price="1.8", won=False),
        ]
        bankroll = Decimal("1000")

        full_kelly_path = replay_bankroll(bets, FullKelly(), initial_bankroll=bankroll)
        quarter_kelly_path = replay_bankroll(
            bets, FractionalKelly(fraction=0.25), initial_bankroll=bankroll
        )
        flat_path = replay_bankroll(
            bets, FlatStaking(fraction=Decimal("0.02")), initial_bankroll=bankroll
        )

        # Same sequence, different policies -> generally different outcomes.
        assert (
            len(
                {
                    full_kelly_path.final_bankroll,
                    quarter_kelly_path.final_bankroll,
                    flat_path.final_bankroll,
                }
            )
            > 1
        )


class TestRiskOfRuin:
    def test_empty_paths_has_zero_risk_of_ruin(self) -> None:
        assert risk_of_ruin([]) == 0.0

    def test_computes_the_fraction_of_ruined_paths(self) -> None:
        ruined = replay_bankroll(
            [_settled_bet("fx-1", model_probability=0.6, price="2.0", won=False)],
            FlatStaking(fraction=Decimal("1")),
            initial_bankroll=Decimal("100"),
        )
        survived = replay_bankroll(
            [_settled_bet("fx-1", model_probability=0.6, price="2.0", won=True)],
            FlatStaking(fraction=Decimal("1")),
            initial_bankroll=Decimal("100"),
        )

        assert risk_of_ruin([ruined, ruined, survived, survived]) == pytest.approx(0.5)


class TestMonteCarloBankrollSimulation:
    def test_a_certain_win_never_ruins_and_every_path_agrees(self) -> None:
        evaluations = [_evaluation(model_probability=1.0, price="2.0")] * 5

        result = monte_carlo_bankroll_simulation(
            evaluations,
            FlatStaking(fraction=Decimal("0.5")),
            initial_bankroll=Decimal("1000"),
            n_simulations=20,
            seed=1,
        )

        assert result.risk_of_ruin == 0.0
        assert all(not path.ruined for path in result.paths)
        # Deterministic given p=1.0: every path lands on the same bankroll.
        assert result.mean_final_bankroll == result.median_final_bankroll
        assert len({path.final_bankroll for path in result.paths}) == 1

    def test_a_certain_loss_with_full_flat_staking_always_ruins(self) -> None:
        evaluations = [_evaluation(model_probability=0.0, price="2.0")] * 3

        result = monte_carlo_bankroll_simulation(
            evaluations,
            FlatStaking(fraction=Decimal("1")),
            initial_bankroll=Decimal("1000"),
            n_simulations=10,
            seed=1,
        )

        assert result.risk_of_ruin == 1.0
        assert all(path.ruined for path in result.paths)
        assert result.mean_final_bankroll == Decimal("0")

    def test_reproducible_given_the_same_seed(self) -> None:
        evaluations = [_evaluation(model_probability=0.55, price="2.0")] * 10

        result_a = monte_carlo_bankroll_simulation(
            evaluations,
            FractionalKelly(fraction=0.25),
            initial_bankroll=Decimal("1000"),
            n_simulations=50,
            seed=42,
        )
        result_b = monte_carlo_bankroll_simulation(
            evaluations,
            FractionalKelly(fraction=0.25),
            initial_bankroll=Decimal("1000"),
            n_simulations=50,
            seed=42,
        )

        assert result_a.paths == result_b.paths

    def test_different_seeds_produce_different_paths(self) -> None:
        evaluations = [_evaluation(model_probability=0.55, price="2.0")] * 10

        result_a = monte_carlo_bankroll_simulation(
            evaluations,
            FractionalKelly(fraction=0.25),
            initial_bankroll=Decimal("1000"),
            n_simulations=50,
            seed=1,
        )
        result_b = monte_carlo_bankroll_simulation(
            evaluations,
            FractionalKelly(fraction=0.25),
            initial_bankroll=Decimal("1000"),
            n_simulations=50,
            seed=2,
        )

        assert result_a.paths != result_b.paths

    def test_an_empty_evaluation_sequence_yields_the_initial_bankroll_for_every_path(self) -> None:
        result = monte_carlo_bankroll_simulation(
            [],
            FlatStaking(fraction=Decimal("0.1")),
            initial_bankroll=Decimal("500"),
            n_simulations=5,
            seed=1,
        )

        assert all(path.final_bankroll == Decimal("500") for path in result.paths)
        assert result.risk_of_ruin == 0.0
        assert result.mean_final_bankroll == Decimal("500")
        assert result.median_final_bankroll == Decimal("500")

    def test_a_non_positive_n_simulations_is_rejected(self) -> None:
        evaluations = [_evaluation(model_probability=0.6, price="2.0")]

        with pytest.raises(DomainError):
            monte_carlo_bankroll_simulation(
                evaluations,
                FlatStaking(fraction=Decimal("0.1")),
                initial_bankroll=Decimal("1000"),
                n_simulations=0,
            )

    def test_a_non_positive_initial_bankroll_is_rejected(self) -> None:
        evaluations = [_evaluation(model_probability=0.6, price="2.0")]

        with pytest.raises(DomainError):
            monte_carlo_bankroll_simulation(
                evaluations,
                FlatStaking(fraction=Decimal("0.1")),
                initial_bankroll=Decimal("0"),
                n_simulations=10,
            )

    def test_risk_of_ruin_is_higher_for_a_more_aggressive_fraction(self) -> None:
        # A mediocre, high-variance edge: aggressive sizing should breach a
        # practical ruin floor far more often over many simulated paths than
        # conservative sizing. Proportional staking approaches, but never
        # exactly reaches, zero -- which is exactly why `ruin_threshold` is a
        # parameter rather than a hardcoded zero: a nonzero floor is what
        # makes "ruin" observable at all for fractional-of-bankroll policies.
        evaluations = [_evaluation(model_probability=0.52, price="2.3")] * 40
        floor = Decimal("50")

        aggressive = monte_carlo_bankroll_simulation(
            evaluations,
            FlatStaking(fraction=Decimal("0.5")),
            initial_bankroll=Decimal("1000"),
            n_simulations=200,
            seed=7,
            ruin_threshold=floor,
        )
        conservative = monte_carlo_bankroll_simulation(
            evaluations,
            FlatStaking(fraction=Decimal("0.01")),
            initial_bankroll=Decimal("1000"),
            n_simulations=200,
            seed=7,
            ruin_threshold=floor,
        )

        assert aggressive.risk_of_ruin > conservative.risk_of_ruin

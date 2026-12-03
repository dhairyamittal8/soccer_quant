"""Tests for soccer_quant.models.ensemble.model.

Per docs/ARCHITECTURE.md §8.5's "running and returning a number is not
evidence of correctness" -- the same standard `test_dixon_coles_model.py`,
`test_bayesian_model.py`, and `test_model.py` (LightGBM) apply:

1. `_softmax3` and `EnsembleParameters.predict` are checked against
   hand-computed arithmetic -- no fitting involved.
2. `fit`'s error/determinism behaviour and its identifiability constraint
   (AWAY's weights/intercept fixed at exactly `0.0`) are checked directly.
3. `fit` is checked by recovering a known signal from synthetic data: a
   source whose probabilities are genuinely informative about the outcome
   should end up with a materially larger fitted weight than a source
   whose probabilities carry no information at all -- the actual point of
   stacking, not merely "it runs and returns three numbers that sum to 1."
"""

from __future__ import annotations

import math
import random

import numpy as np
import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models.ensemble.model import (
    EnsembleObservation,
    EnsembleParameters,
    _design_matrices,
    _neg_log_likelihood,
    _neg_log_likelihood_and_gradient,
    _softmax3,
    fit,
)
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities


def _probabilities(home: float, draw: float, away: float) -> MatchWinnerProbabilities:
    return MatchWinnerProbabilities(home=home, draw=draw, away=away)


class TestSoftmax3:
    def test_equal_logits_give_equal_probabilities(self) -> None:
        home, draw, away = _softmax3(1.0, 1.0, 1.0)

        assert home == pytest.approx(1 / 3)
        assert draw == pytest.approx(1 / 3)
        assert away == pytest.approx(1 / 3)

    def test_all_zero_logits_give_the_uniform_distribution(self) -> None:
        home, draw, away = _softmax3(0.0, 0.0, 0.0)

        assert (home, draw, away) == pytest.approx((1 / 3, 1 / 3, 1 / 3))

    def test_output_always_sums_to_one(self) -> None:
        home, draw, away = _softmax3(3.2, -1.7, 0.4)

        assert home + draw + away == pytest.approx(1.0)

    def test_a_much_larger_logit_dominates(self) -> None:
        home, draw, away = _softmax3(50.0, 0.0, 0.0)

        assert home == pytest.approx(1.0, abs=1e-6)
        assert draw < 1e-6
        assert away < 1e-6

    def test_does_not_overflow_on_extreme_logits(self) -> None:
        # exp(1000) overflows a plain float; the max-subtraction trick
        # must keep this finite and correctly ordered regardless.
        home, draw, away = _softmax3(1000.0, 999.0, 0.0)

        assert math.isfinite(home)
        assert home > draw > away


class TestPredict:
    def test_zero_weights_and_intercepts_give_the_uniform_distribution(self) -> None:
        # The identifiability baseline: with every free parameter at its
        # initial-guess-adjacent zero, the ensemble has learned nothing
        # and every category's logit is 0 -- including AWAY's, which is
        # *always* 0 by construction.
        params = EnsembleParameters(
            source_names=("a",),
            weights={"a": (0.0, 0.0, 0.0)},
            intercepts=(0.0, 0.0, 0.0),
        )

        result = params.predict({"a": _probabilities(0.9, 0.05, 0.05)})

        assert result.home == pytest.approx(1 / 3)
        assert result.draw == pytest.approx(1 / 3)
        assert result.away == pytest.approx(1 / 3)

    def test_combines_two_sources_via_the_documented_diagonal_weighting(self) -> None:
        params = EnsembleParameters(
            source_names=("a", "b"),
            weights={"a": (2.0, 1.0, 0.0), "b": (0.5, 3.0, 0.0)},
            intercepts=(0.1, -0.2, 0.0),
        )
        by_source = {"a": _probabilities(0.6, 0.3, 0.1), "b": _probabilities(0.2, 0.5, 0.3)}

        result = params.predict(by_source)

        expected_z_home = 0.1 + 2.0 * 0.6 + 0.5 * 0.2
        expected_z_draw = -0.2 + 1.0 * 0.3 + 3.0 * 0.5
        expected_home, expected_draw, expected_away = _softmax3(
            expected_z_home, expected_z_draw, 0.0
        )
        assert result.home == pytest.approx(expected_home)
        assert result.draw == pytest.approx(expected_draw)
        assert result.away == pytest.approx(expected_away)

    def test_result_always_sums_to_one(self) -> None:
        params = EnsembleParameters(
            source_names=("a", "b"),
            weights={"a": (3.1, -2.0, 0.0), "b": (0.7, 1.4, 0.0)},
            intercepts=(0.5, -0.5, 0.0),
        )

        result = params.predict(
            {"a": _probabilities(0.4, 0.3, 0.3), "b": _probabilities(0.1, 0.1, 0.8)}
        )

        assert result.home + result.draw + result.away == pytest.approx(1.0)

    def test_a_missing_required_source_raises(self) -> None:
        params = EnsembleParameters(
            source_names=("a", "b"),
            weights={"a": (1.0, 1.0, 0.0), "b": (1.0, 1.0, 0.0)},
            intercepts=(0.0, 0.0, 0.0),
        )

        with pytest.raises(DomainError, match="missing"):
            params.predict({"a": _probabilities(0.5, 0.3, 0.2)})

    def test_an_extra_unrequired_source_is_ignored(self) -> None:
        params = EnsembleParameters(
            source_names=("a",),
            weights={"a": (1.0, 1.0, 0.0)},
            intercepts=(0.0, 0.0, 0.0),
        )

        with_extra = params.predict(
            {
                "a": _probabilities(0.5, 0.3, 0.2),
                "bookmaker_implied": _probabilities(0.9, 0.05, 0.05),
            }
        )
        without_extra = params.predict({"a": _probabilities(0.5, 0.3, 0.2)})

        assert with_extra == without_extra


class TestFitErrors:
    def test_no_observations_raises(self) -> None:
        with pytest.raises(DomainError, match="no observations"):
            fit([])

    def test_inconsistent_source_names_across_observations_raises(self) -> None:
        observations = [
            EnsembleObservation(
                by_source={"a": _probabilities(0.5, 0.3, 0.2)}, actual=MatchWinnerSelection.HOME
            ),
            EnsembleObservation(
                by_source={"a": _probabilities(0.4, 0.3, 0.3), "b": _probabilities(0.3, 0.3, 0.4)},
                actual=MatchWinnerSelection.AWAY,
            ),
        ]

        with pytest.raises(DomainError, match="same set of sources"):
            fit(observations)


class TestFitIdentifiability:
    def test_away_weights_and_intercept_are_always_exactly_zero(self) -> None:
        observations = [
            EnsembleObservation(
                by_source={"a": _probabilities(0.6, 0.25, 0.15)}, actual=MatchWinnerSelection.HOME
            ),
            EnsembleObservation(
                by_source={"a": _probabilities(0.2, 0.3, 0.5)}, actual=MatchWinnerSelection.AWAY
            ),
            EnsembleObservation(
                by_source={"a": _probabilities(0.3, 0.5, 0.2)}, actual=MatchWinnerSelection.DRAW
            ),
        ]

        result = fit(observations)

        assert result.weights["a"][2] == 0.0
        assert result.intercepts[2] == 0.0

    def test_source_names_are_sorted_regardless_of_observation_key_order(self) -> None:
        observations = [
            EnsembleObservation(
                by_source={
                    "z_source": _probabilities(0.5, 0.3, 0.2),
                    "a_source": _probabilities(0.4, 0.3, 0.3),
                },
                actual=MatchWinnerSelection.HOME,
            )
        ]

        result = fit(observations)

        assert result.source_names == ("a_source", "z_source")


class TestFitIsDeterministic:
    def test_the_same_observations_produce_identical_parameters(self) -> None:
        observations = [
            EnsembleObservation(
                by_source={
                    "a": _probabilities(0.6, 0.25, 0.15),
                    "b": _probabilities(0.4, 0.3, 0.3),
                },
                actual=MatchWinnerSelection.HOME,
            ),
            EnsembleObservation(
                by_source={"a": _probabilities(0.2, 0.3, 0.5), "b": _probabilities(0.3, 0.3, 0.4)},
                actual=MatchWinnerSelection.AWAY,
            ),
            EnsembleObservation(
                by_source={"a": _probabilities(0.3, 0.5, 0.2), "b": _probabilities(0.3, 0.4, 0.3)},
                actual=MatchWinnerSelection.DRAW,
            ),
        ]

        first = fit(observations)
        second = fit(observations)

        assert first.weights == second.weights
        assert first.intercepts == second.intercepts


class TestFitLearnsSourceQuality:
    """The evidentiary-bar test (§8.5): a source whose probabilities are
    genuinely informative about the outcome should end up with a
    materially larger fitted weight than a source whose probabilities are
    a constant, uninformative guess -- this is the entire point of
    stacking, not an incidental property.
    """

    def test_an_informative_source_outweighs_an_uninformative_one(self) -> None:
        rng = random.Random(42)
        observations = []
        for _ in range(300):
            r = rng.random()
            if r < 0.45:
                actual = MatchWinnerSelection.HOME
                good = _probabilities(0.70, 0.20, 0.10)
            elif r < 0.70:
                actual = MatchWinnerSelection.DRAW
                good = _probabilities(0.20, 0.60, 0.20)
            else:
                actual = MatchWinnerSelection.AWAY
                good = _probabilities(0.10, 0.20, 0.70)

            # Constant regardless of the actual outcome -- carries no
            # information a fit could ever exploit.
            bad = _probabilities(0.45, 0.25, 0.30)

            observations.append(
                EnsembleObservation(by_source={"good": good, "bad": bad}, actual=actual)
            )

        result = fit(observations)

        good_magnitude = math.hypot(*result.weights["good"][:2])
        bad_magnitude = math.hypot(*result.weights["bad"][:2])
        assert good_magnitude > 10 * bad_magnitude

        # And the ensemble's own prediction should follow the informative
        # source's opinion when given a fresh, clearly-HOME case.
        prediction = result.predict({"good": _probabilities(0.70, 0.20, 0.10), "bad": bad})
        assert prediction.home > 0.8

    def test_two_equally_informative_sources_both_receive_substantial_weight(self) -> None:
        rng = random.Random(7)
        observations = []
        for _ in range(300):
            r = rng.random()
            if r < 0.45:
                actual = MatchWinnerSelection.HOME
                probabilities = _probabilities(0.70, 0.20, 0.10)
            elif r < 0.70:
                actual = MatchWinnerSelection.DRAW
                probabilities = _probabilities(0.20, 0.60, 0.20)
            else:
                actual = MatchWinnerSelection.AWAY
                probabilities = _probabilities(0.10, 0.20, 0.70)

            observations.append(
                EnsembleObservation(
                    by_source={"one": probabilities, "two": probabilities}, actual=actual
                )
            )

        result = fit(observations)

        one_magnitude = math.hypot(*result.weights["one"][:2])
        two_magnitude = math.hypot(*result.weights["two"][:2])
        assert one_magnitude > 1.0
        assert two_magnitude > 1.0


class TestVectorizedObjective:
    """`fit` optimizes the vectorized objective; it must equal the scalar
    reference `_neg_log_likelihood` and carry an exact gradient."""

    @staticmethod
    def _observations(seed: int) -> list[EnsembleObservation]:
        rng = np.random.default_rng(seed)
        selections = (
            MatchWinnerSelection.HOME,
            MatchWinnerSelection.DRAW,
            MatchWinnerSelection.AWAY,
        )
        observations = []
        for _ in range(200):
            by_source = {}
            for name in ("a", "b", "c"):
                h, d, a = rng.dirichlet([3.0, 2.0, 2.0])
                by_source[name] = MatchWinnerProbabilities(home=h, draw=d, away=a)
            observations.append(
                EnsembleObservation(by_source=by_source, actual=selections[int(rng.integers(3))])
            )
        return observations

    @pytest.mark.parametrize("seed", [0, 1])
    def test_value_and_gradient(self, seed: int) -> None:
        observations = self._observations(seed)
        names = ("a", "b", "c")
        theta = np.random.default_rng(seed + 10).normal(0.0, 1.0, 2 * len(names) + 2)
        home, draw, actual = _design_matrices(observations, names)
        value, gradient = _neg_log_likelihood_and_gradient(theta, home, draw, actual)
        assert value == pytest.approx(_neg_log_likelihood(theta, observations, names), rel=1e-10)
        step = 1e-6
        numeric = np.array(
            [
                (
                    _neg_log_likelihood_and_gradient(theta + step * e, home, draw, actual)[0]
                    - _neg_log_likelihood_and_gradient(theta - step * e, home, draw, actual)[0]
                )
                / (2 * step)
                for e in np.eye(theta.size)
            ]
        )
        np.testing.assert_allclose(gradient, numeric, rtol=1e-5, atol=1e-5)

"""Tests for soccer_quant.models.elo_baseline.

Recovery from synthetic data (sampled from the model's own generating
process with a fixed seed, so this is deterministic) follows the same
pattern `test_dixon_coles_model.py` uses and for the same reason: an
ordinal logit fit has no simpler closed-form check, so correctness is
demonstrated by showing the optimizer finds parameters close to ones a
dataset was actually generated from.
"""

from __future__ import annotations

import numpy as np
import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models.elo_baseline import EloBaselineParameters, fit


class TestPredict:
    def test_probabilities_sum_to_one(self) -> None:
        params = EloBaselineParameters(
            beta=0.005, threshold_away_draw=-0.2, threshold_draw_home=0.2
        )
        probs = params.predict(50.0)
        assert probs.home + probs.draw + probs.away == pytest.approx(1.0)

    def test_a_larger_home_elo_advantage_increases_home_win_probability(self) -> None:
        params = EloBaselineParameters(
            beta=0.005, threshold_away_draw=-0.2, threshold_draw_home=0.2
        )
        assert params.predict(300.0).home > params.predict(0.0).home > params.predict(-300.0).home

    def test_zero_elo_diff_is_symmetric_only_if_thresholds_are(self) -> None:
        params = EloBaselineParameters(
            beta=0.005, threshold_away_draw=-0.2, threshold_draw_home=0.2
        )
        probs = params.predict(0.0)
        assert probs.home == pytest.approx(probs.away)


class TestFit:
    def test_empty_observations_raises(self) -> None:
        with pytest.raises(DomainError):
            fit([])

    def test_fit_is_deterministic(self) -> None:
        observations = [
            (150.0, MatchWinnerSelection.HOME),
            (-80.0, MatchWinnerSelection.AWAY),
            (10.0, MatchWinnerSelection.DRAW),
            (220.0, MatchWinnerSelection.HOME),
            (-200.0, MatchWinnerSelection.AWAY),
        ]
        first = fit(observations)
        second = fit(observations)
        assert first == second

    def test_recovers_a_higher_home_probability_for_a_stronger_home_side(self) -> None:
        # Lopsided but unambiguous training signal: a large positive
        # elo_diff should always fit to a higher home-win probability than
        # a large negative one, regardless of the exact recovered
        # parameters.
        observations = [
            (300.0, MatchWinnerSelection.HOME),
            (280.0, MatchWinnerSelection.HOME),
            (250.0, MatchWinnerSelection.DRAW),
            (-250.0, MatchWinnerSelection.DRAW),
            (-280.0, MatchWinnerSelection.AWAY),
            (-300.0, MatchWinnerSelection.AWAY),
        ]
        params = fit(observations)
        assert params.predict(300.0).home > params.predict(-300.0).home


class TestFitRecoversKnownParameters:
    def test_recovers_beta_and_thresholds_from_synthetic_data(self) -> None:
        from soccer_quant.models.elo_baseline import _category_probabilities

        rng = np.random.default_rng(7)
        true_beta = 0.005
        true_threshold_away_draw = -0.25
        true_threshold_draw_home = 0.25
        order = [
            MatchWinnerSelection.AWAY,
            MatchWinnerSelection.DRAW,
            MatchWinnerSelection.HOME,
        ]

        observations = []
        for _ in range(2000):
            elo_diff = float(rng.uniform(-400, 400))
            probabilities = _category_probabilities(
                true_beta, true_threshold_away_draw, true_threshold_draw_home, elo_diff
            )
            index = int(rng.choice(3, p=probabilities))
            observations.append((elo_diff, order[index]))

        params = fit(observations)

        assert params.beta == pytest.approx(true_beta, abs=0.002)
        assert params.threshold_away_draw == pytest.approx(true_threshold_away_draw, abs=0.15)
        assert params.threshold_draw_home == pytest.approx(true_threshold_draw_home, abs=0.15)

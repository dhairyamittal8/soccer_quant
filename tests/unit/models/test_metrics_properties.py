"""Property-style tests for soccer_quant.models.metrics.

Randomized (fixed-seed) checks that `ranked_probability_score` stays within
its documented bounds and behaves consistently for any valid forecast, not
just the hand-computed examples in test_metrics.py.
"""

from __future__ import annotations

import random

import pytest

from soccer_quant.models.metrics import ranked_probability_score

_SEED = 20260804
_TRIALS = 200


def _random_probabilities(rng: random.Random, categories: int) -> list[float]:
    """A random probability vector over `categories` categories, summing to 1."""
    cuts = sorted(rng.uniform(0.0, 1.0) for _ in range(categories - 1))
    bounds = [0.0, *cuts, 1.0]
    return [bounds[i + 1] - bounds[i] for i in range(categories)]


class TestRankedProbabilityScoreInvariants:
    def test_score_is_always_within_zero_one_for_three_categories(self) -> None:
        rng = random.Random(_SEED)
        for _ in range(_TRIALS):
            probabilities = _random_probabilities(rng, 3)
            actual_index = rng.randrange(3)
            score = ranked_probability_score(probabilities, actual_index)
            assert 0.0 <= score <= 1.0 + 1e-9

    def test_score_is_always_within_zero_one_for_a_random_category_count(self) -> None:
        rng = random.Random(_SEED)
        for _ in range(_TRIALS):
            categories = rng.randint(2, 6)
            probabilities = _random_probabilities(rng, categories)
            actual_index = rng.randrange(categories)
            score = ranked_probability_score(probabilities, actual_index)
            assert 0.0 <= score <= 1.0 + 1e-9

    def test_certainty_on_the_true_category_always_scores_zero(self) -> None:
        rng = random.Random(_SEED)
        for _ in range(_TRIALS):
            categories = rng.randint(2, 6)
            actual_index = rng.randrange(categories)
            probabilities = [0.0] * categories
            probabilities[actual_index] = 1.0
            assert ranked_probability_score(probabilities, actual_index) == pytest.approx(
                0.0, abs=1e-9
            )

    def test_score_never_decreases_as_the_true_category_moves_further_from_certainty(
        self,
    ) -> None:
        # Certain on category 0; the score for the true category actually
        # being category k must be non-decreasing in k, since each step
        # moves the truth further from where all the mass sits.
        rng = random.Random(_SEED)
        for _ in range(_TRIALS):
            categories = rng.randint(3, 6)
            probabilities = [0.0] * categories
            probabilities[0] = 1.0
            scores = [
                ranked_probability_score(probabilities, actual_index)
                for actual_index in range(categories)
            ]
            assert scores == sorted(scores)

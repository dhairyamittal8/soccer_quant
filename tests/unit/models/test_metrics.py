"""Tests for soccer_quant.models.metrics."""

from __future__ import annotations

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.models.metrics import ranked_probability_score


class TestRankedProbabilityScore:
    def test_a_perfect_forecast_scores_zero(self) -> None:
        assert ranked_probability_score([1.0, 0.0, 0.0], actual_index=0) == pytest.approx(0.0)
        assert ranked_probability_score([0.0, 1.0, 0.0], actual_index=1) == pytest.approx(0.0)
        assert ranked_probability_score([0.0, 0.0, 1.0], actual_index=2) == pytest.approx(0.0)

    def test_hand_computed_example(self) -> None:
        # probabilities = [0.5, 0.25, 0.25], actual category 0:
        # i=0: cum_pred=0.5, cum_actual=1.0, diff^2=0.25
        # i=1: cum_pred=0.75, cum_actual=1.0, diff^2=0.0625
        # RPS = (0.25 + 0.0625) / 2 = 0.15625
        assert ranked_probability_score([0.5, 0.25, 0.25], actual_index=0) == pytest.approx(0.15625)

    def test_missing_onto_the_furthest_category_scores_the_theoretical_maximum(self) -> None:
        # Certain on category 0, but category 2 (furthest away on the
        # ordinal scale) actually occurs: the worst possible score, 1.0.
        assert ranked_probability_score([1.0, 0.0, 0.0], actual_index=2) == pytest.approx(1.0)

    def test_a_near_miss_scores_less_than_a_far_miss(self) -> None:
        # Certain on category 0; missing onto the adjacent category 1 must
        # be penalized less than missing onto the far category 2 -- the
        # property that distinguishes RPS from an unordered Brier score.
        near_miss = ranked_probability_score([1.0, 0.0, 0.0], actual_index=1)
        far_miss = ranked_probability_score([1.0, 0.0, 0.0], actual_index=2)
        assert near_miss < far_miss

    def test_uniform_forecast_over_three_categories(self) -> None:
        # i=0: cum_pred=1/3, cum_actual=1.0, diff^2=(2/3)^2=4/9
        # i=1: cum_pred=2/3, cum_actual=1.0, diff^2=(1/3)^2=1/9
        # RPS = (4/9 + 1/9) / 2 = (5/9)/2 = 5/18
        assert ranked_probability_score([1 / 3, 1 / 3, 1 / 3], actual_index=0) == pytest.approx(
            5 / 18
        )

    def test_fewer_than_two_categories_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            ranked_probability_score([1.0], actual_index=0)

    def test_actual_index_out_of_range_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            ranked_probability_score([0.5, 0.5], actual_index=2)

    def test_probabilities_not_summing_to_one_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            ranked_probability_score([0.5, 0.3], actual_index=0)

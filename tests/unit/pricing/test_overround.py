"""Tests for soccer_quant.pricing.overround.

Per docs/ARCHITECTURE.md §8.5's "running and returning a number is not
evidence of correctness": `shin_overround_removal` is checked against
https://github.com/mberk/shin's own published worked examples -- the only
two concrete numerical cases documented in that reference implementation's
README -- the same standard `models.dixon_coles.model.tau`'s own test
suite applies against Dixon & Coles (1997)'s published equations.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.pricing.overround import (
    proportional_overround_removal,
    raw_implied_probabilities,
    shin_overround_removal,
)


def _odds(*values: str) -> list[Decimal]:
    return [Decimal(value) for value in values]


class TestRawImpliedProbabilities:
    def test_each_value_is_one_over_price(self) -> None:
        result = raw_implied_probabilities(_odds("2.0", "4.0"))

        assert result == pytest.approx((0.5, 0.25))

    def test_sums_to_the_books_overround_not_one(self) -> None:
        # 1/1.9 + 1/3.6 + 1/4.2 > 1: a real book, priced with margin.
        result = raw_implied_probabilities(_odds("1.9", "3.6", "4.2"))

        assert sum(result) > 1.0

    def test_preserves_input_order(self) -> None:
        result = raw_implied_probabilities(_odds("4.0", "2.0"))

        assert result == pytest.approx((0.25, 0.5))

    def test_fewer_than_two_selections_raises(self) -> None:
        with pytest.raises(DomainError, match="at least two"):
            raw_implied_probabilities(_odds("2.0"))

    def test_zero_selections_raises(self) -> None:
        with pytest.raises(DomainError, match="at least two"):
            raw_implied_probabilities([])


class TestProportionalOverroundRemoval:
    def test_sums_to_exactly_one(self) -> None:
        result = proportional_overround_removal(_odds("1.9", "3.6", "4.2"))

        assert sum(result) == pytest.approx(1.0)

    def test_a_theoretically_fair_book_is_unchanged(self) -> None:
        # 1/2 + 1/2 = 1 exactly: nothing to remove.
        result = proportional_overround_removal(_odds("2.0", "2.0"))

        assert result == pytest.approx((0.5, 0.5))

    def test_preserves_relative_ordering(self) -> None:
        result = proportional_overround_removal(_odds("1.5", "4.0", "8.0"))

        assert result[0] > result[1] > result[2]

    def test_matches_hand_computed_values(self) -> None:
        # raw = (0.5, 0.25), overround = 0.75, normalized = (2/3, 1/3).
        result = proportional_overround_removal(_odds("2.0", "4.0"))

        assert result == pytest.approx((2 / 3, 1 / 3))

    def test_fewer_than_two_selections_raises(self) -> None:
        with pytest.raises(DomainError, match="at least two"):
            proportional_overround_removal(_odds("2.0"))


class TestShinOverroundRemoval:
    """Validated against https://github.com/mberk/shin's own two published
    worked examples."""

    def test_three_way_book_matches_the_published_reference(self) -> None:
        result = shin_overround_removal(_odds("2.6", "2.4", "4.3"))

        assert result.z == pytest.approx(0.0169, abs=1e-4)
        assert result.probabilities == pytest.approx((0.3730, 0.4048, 0.2222), abs=1e-4)

    def test_two_way_book_matches_the_published_reference(self) -> None:
        result = shin_overround_removal(_odds("1.5", "2.74"))

        assert result.z == pytest.approx(0.0317, abs=1e-4)
        assert result.probabilities == pytest.approx((0.6509, 0.3491), abs=1e-4)

    def test_probabilities_sum_to_one(self) -> None:
        result = shin_overround_removal(_odds("1.9", "3.6", "4.2"))

        assert sum(result.probabilities) == pytest.approx(1.0)

    def test_z_is_strictly_between_zero_and_one(self) -> None:
        result = shin_overround_removal(_odds("1.9", "3.6", "4.2"))

        assert 0.0 < result.z < 1.0

    def test_fewer_than_two_selections_raises(self) -> None:
        with pytest.raises(DomainError, match="at least two"):
            shin_overround_removal(_odds("2.0"))

    def test_a_book_with_no_overround_at_all_raises(self) -> None:
        # 1/2 + 1/2 = 1 exactly: no margin for Shin's insider-trading
        # model to attribute to anyone.
        with pytest.raises(DomainError, match="no valid z"):
            shin_overround_removal(_odds("2.0", "2.0"))

    def test_corrects_the_favourite_longshot_bias_more_than_proportional_does(self) -> None:
        # Shin's own documented property: it gives the favourite the
        # highest fair probability and the underdog the lowest, relative
        # to proportional removal -- the correction the method exists for.
        odds = _odds("1.5", "4.0", "8.0")

        shin = shin_overround_removal(odds)
        proportional = proportional_overround_removal(odds)

        assert shin.probabilities[0] > proportional[0]  # favourite: higher
        assert shin.probabilities[-1] < proportional[-1]  # longshot: lower

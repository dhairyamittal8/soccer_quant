"""Tests for soccer_quant.pricing.expected_value.

Two kinds of evidence:

1. `expected_value` is checked against the standard decimal-odds
   per-unit-staked formula (`p * price - 1`) by hand-computed example, and
   proven to depend only on the raw price -- not on which `devig` method
   produced `market_probability` -- since that is the property that makes
   "the payout side must use the raw price" more than a docstring claim.
2. `market_probability`/`edge` are checked against `overround
   .proportional_overround_removal`'s own output for the same book
   directly, proving this module genuinely composes with Commit 1 rather
   than reimplementing devigging inline.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.pricing.expected_value import expected_values
from soccer_quant.pricing.overround import (
    proportional_overround_removal,
    shin_overround_removal,
)


def _odds(*values: str) -> list[Decimal]:
    return [Decimal(value) for value in values]


class TestExpectedValueArithmetic:
    def test_matches_the_standard_decimal_odds_formula(self) -> None:
        # p * price - 1, by hand: 0.55 * 1.9 - 1 = 0.045.
        result = expected_values([0.55, 0.45], _odds("1.9", "1.9"))

        assert result[0].expected_value == pytest.approx(0.045)
        assert result[1].expected_value == pytest.approx(0.45 * 1.9 - 1.0)

    def test_a_price_that_exactly_matches_the_models_own_fair_odds_has_zero_ev(self) -> None:
        # Fair odds for p=0.4 is 1/0.4 = 2.5 -- betting your own break-even
        # price has, by definition, zero expected value.
        result = expected_values([0.4, 0.6], _odds("2.5", "1.666666666666667"))

        assert result[0].expected_value == pytest.approx(0.0, abs=1e-6)

    def test_a_price_below_fair_odds_has_negative_ev(self) -> None:
        # Fair odds for p=0.5 is 2.0; 1.8 pays less than fair.
        result = expected_values([0.5, 0.5], _odds("1.8", "2.3"))

        assert result[0].expected_value < 0.0

    def test_a_price_above_fair_odds_has_positive_ev(self) -> None:
        # Fair odds for p=0.5 is 2.0; 2.3 pays more than fair.
        result = expected_values([0.5, 0.5], _odds("1.8", "2.3"))

        assert result[1].expected_value > 0.0

    def test_expected_value_does_not_depend_on_which_devig_method_produced_market_probability(
        self,
    ) -> None:
        # The payout side of EV uses only the raw price and the model's
        # own probability -- proportional and Shin's method disagree about
        # market_probability/edge for this book, but must agree on
        # expected_value exactly, since neither touches it.
        model_probabilities = [0.6, 0.25, 0.15]
        prices = _odds("1.5", "4.0", "8.0")

        proportional_result = expected_values(model_probabilities, prices)
        shin_result = expected_values(
            model_probabilities,
            prices,
            devig=lambda p: shin_overround_removal(p).probabilities,
        )

        for a, b in zip(proportional_result, shin_result, strict=True):
            assert a.expected_value == pytest.approx(b.expected_value)
        # But the market-facing fields genuinely differ between methods --
        # otherwise this test would not be exercising anything.
        assert proportional_result[0].market_probability != pytest.approx(
            shin_result[0].market_probability, abs=1e-9
        )


class TestMarketProbabilityAndEdge:
    def test_market_probability_matches_proportional_overround_removal_directly(self) -> None:
        prices = _odds("1.9", "3.6", "4.2")
        expected_market = proportional_overround_removal(prices)

        result = expected_values([0.5, 0.3, 0.2], prices)

        for outcome, market_probability in zip(result, expected_market, strict=True):
            assert outcome.market_probability == pytest.approx(market_probability)

    def test_edge_is_model_minus_market_probability(self) -> None:
        prices = _odds("1.9", "3.6", "4.2")

        result = expected_values([0.5, 0.3, 0.2], prices)

        for outcome in result:
            assert outcome.edge == pytest.approx(
                outcome.model_probability - outcome.market_probability
            )

    def test_a_custom_devig_callable_is_used_for_market_probability(self) -> None:
        prices = _odds("2.6", "2.4", "4.3")
        expected_shin = shin_overround_removal(prices).probabilities

        result = expected_values(
            [0.4, 0.4, 0.2],
            prices,
            devig=lambda p: shin_overround_removal(p).probabilities,
        )

        for outcome, market_probability in zip(result, expected_shin, strict=True):
            assert outcome.market_probability == pytest.approx(market_probability)


class TestOrderingAndShape:
    def test_results_line_up_positionally_with_the_inputs(self) -> None:
        result = expected_values([0.7, 0.2, 0.1], _odds("1.4", "5.0", "10.0"))

        assert [outcome.model_probability for outcome in result] == [0.7, 0.2, 0.1]
        assert [outcome.price for outcome in result] == _odds("1.4", "5.0", "10.0")

    def test_one_result_per_selection(self) -> None:
        result = expected_values([0.5, 0.5], _odds("1.9", "1.9"))

        assert len(result) == 2


class TestErrors:
    def test_mismatched_lengths_raise(self) -> None:
        with pytest.raises(DomainError, match="same length"):
            expected_values([0.5, 0.3, 0.2], _odds("1.9", "3.6"))

    def test_a_book_too_small_to_devig_raises(self) -> None:
        # Propagated from overround._require_book via the default devig,
        # not re-implemented here.
        with pytest.raises(DomainError, match="at least two"):
            expected_values([1.0], _odds("2.0"))

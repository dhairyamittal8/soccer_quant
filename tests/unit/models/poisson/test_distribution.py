"""Tests for soccer_quant.models.poisson.distribution."""

from __future__ import annotations

import math

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.models.poisson.distribution import poisson_log_pmf, poisson_pmf


class TestPoissonPmf:
    def test_matches_the_textbook_formula(self) -> None:
        lam = 1.5
        k = 2
        expected = math.exp(-lam) * lam**k / math.factorial(k)
        assert poisson_pmf(k, lam) == pytest.approx(expected)

    def test_zero_rate_is_certain_to_be_zero(self) -> None:
        assert poisson_pmf(0, 0.0) == pytest.approx(1.0)
        assert poisson_pmf(1, 0.0) == pytest.approx(0.0)

    def test_negative_k_has_zero_probability(self) -> None:
        assert poisson_pmf(-1, 1.2) == 0.0

    def test_negative_rate_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            poisson_pmf(0, -0.1)

    def test_probabilities_over_a_wide_support_sum_to_one(self) -> None:
        lam = 3.2
        total = sum(poisson_pmf(k, lam) for k in range(0, 100))
        assert total == pytest.approx(1.0, abs=1e-9)


class TestPoissonLogPmf:
    def test_matches_the_log_of_the_pmf(self) -> None:
        lam = 2.3
        k = 4
        assert poisson_log_pmf(k, lam) == pytest.approx(math.log(poisson_pmf(k, lam)))

    def test_zero_rate_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            poisson_log_pmf(0, 0.0)

    def test_negative_k_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            poisson_log_pmf(-1, 1.0)

    def test_stays_finite_for_a_large_goal_count(self) -> None:
        # k! itself would overflow a float well before k=200; the lgamma
        # form must not.
        assert math.isfinite(poisson_log_pmf(200, 5.0))

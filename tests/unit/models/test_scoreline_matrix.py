"""Tests for soccer_quant.models.scoreline_matrix."""

from __future__ import annotations

from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.types import Score
from soccer_quant.models.poisson.distribution import poisson_pmf
from soccer_quant.models.scoreline_matrix import build


class TestBuild:
    def test_probabilities_sum_to_one_with_no_correction(self) -> None:
        matrix = build(1.4, 1.1, rho=0.0)
        assert sum(matrix.probabilities.values()) == pytest.approx(1.0)

    def test_probabilities_sum_to_one_with_a_rho_correction(self) -> None:
        matrix = build(1.4, 1.1, rho=-0.15)
        assert sum(matrix.probabilities.values()) == pytest.approx(1.0)

    def test_rho_zero_matches_independent_poisson_up_to_truncation(self) -> None:
        lambda_home, lambda_away = 1.3, 0.9
        matrix = build(lambda_home, lambda_away, rho=0.0, max_goals=30)
        for x in range(4):
            for y in range(4):
                expected = poisson_pmf(x, lambda_home) * poisson_pmf(y, lambda_away)
                assert matrix.probability(x, y) == pytest.approx(expected, abs=1e-6)

    def test_negative_rho_increases_the_zero_zero_probability(self) -> None:
        # tau(0,0) = 1 - lambda*mu*rho: a negative rho with positive
        # lambda*mu increases the raw weight on 0-0 relative to plain
        # independence, which is the empirical effect rho exists to model.
        with_correction = build(1.2, 1.0, rho=-0.2)
        without_correction = build(1.2, 1.0, rho=0.0)
        assert with_correction.probability(0, 0) > without_correction.probability(0, 0)

    def test_specific_scoreline_probability_matches_the_grid(self) -> None:
        matrix = build(1.5, 1.2)
        assert matrix.probability(2, 1) == matrix.probabilities[Score(home=2, away=1)]

    def test_a_scoreline_beyond_max_goals_has_zero_probability(self) -> None:
        matrix = build(1.5, 1.2, max_goals=5)
        assert matrix.probability(6, 0) == 0.0

    def test_negative_expected_goals_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            build(-1.0, 1.0)

    def test_degenerate_rho_with_all_mass_clipped_to_zero_raises(self) -> None:
        # max_goals=0 means the (0,0) cell is the entire grid; a rho driving
        # tau(0,0) negative there leaves nothing to normalize.
        with pytest.raises(DomainError):
            build(2.0, 2.0, rho=0.5, max_goals=0)


class TestMatchWinnerProbabilities:
    def test_home_draw_away_sum_to_one(self) -> None:
        matrix = build(1.6, 1.0, rho=-0.1)
        total = matrix.home_win_probability + matrix.draw_probability + matrix.away_win_probability
        assert total == pytest.approx(1.0)

    def test_a_stronger_home_side_has_a_higher_home_win_probability(self) -> None:
        matrix = build(2.2, 0.8, rho=-0.1)
        assert matrix.home_win_probability > matrix.away_win_probability

    def test_equal_strengths_favour_neither_side(self) -> None:
        matrix = build(1.3, 1.3, rho=-0.1)
        assert matrix.home_win_probability == pytest.approx(matrix.away_win_probability)

    def test_home_win_probability_matches_a_direct_sum_over_the_grid(self) -> None:
        matrix = build(1.4, 1.1)
        direct = sum(p for score, p in matrix.probabilities.items() if score.home > score.away)
        assert matrix.home_win_probability == pytest.approx(direct)


class TestOverUnderProbabilities:
    def test_default_line_is_the_v1_over_under_line(self) -> None:
        matrix = build(1.4, 1.1)
        assert matrix.over_probability() == matrix.over_probability(Decimal("2.50"))
        assert matrix.under_probability() == matrix.under_probability(Decimal("2.50"))

    def test_over_and_under_sum_to_one_for_a_half_line(self) -> None:
        matrix = build(1.4, 1.1)
        assert matrix.over_probability(Decimal("2.5")) + matrix.under_probability(
            Decimal("2.5")
        ) == pytest.approx(1.0)

    def test_a_whole_number_line_leaves_a_push_residual(self) -> None:
        matrix = build(1.4, 1.1)
        line = Decimal("2")
        push = sum(p for score, p in matrix.probabilities.items() if score.total_goals == line)
        assert push > 0.0
        total = matrix.over_probability(line) + matrix.under_probability(line) + push
        assert total == pytest.approx(1.0)

    def test_a_higher_scoring_fixture_has_a_higher_over_probability(self) -> None:
        high_scoring = build(2.5, 2.0)
        low_scoring = build(0.8, 0.6)
        assert high_scoring.over_probability() > low_scoring.over_probability()


class TestBothTeamsToScoreProbability:
    def test_matches_a_direct_sum_over_the_grid(self) -> None:
        matrix = build(1.4, 1.1, rho=-0.1)
        direct = sum(
            p for score, p in matrix.probabilities.items() if score.home > 0 and score.away > 0
        )
        assert matrix.both_teams_to_score_probability == pytest.approx(direct)

    def test_a_low_scoring_fixture_has_a_lower_btts_probability(self) -> None:
        low_scoring = build(0.5, 0.4)
        high_scoring = build(1.8, 1.6)
        assert (
            low_scoring.both_teams_to_score_probability
            < high_scoring.both_teams_to_score_probability
        )

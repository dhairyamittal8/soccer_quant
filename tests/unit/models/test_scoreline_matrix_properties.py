"""Property-style tests for soccer_quant.models.scoreline_matrix.

Randomized (fixed-seed, so fully deterministic) checks of invariants that
must hold for *any* valid input, not just the hand-picked examples in
test_scoreline_matrix.py: probabilities always sum to 1 and stay within
[0, 1], and the market-probability accessors always compose back into a
whole. No `hypothesis` dependency — plain `random.Random` with a fixed
seed over a realistic parameter range gives the same confidence without
adding a new dependency for a handful of invariant checks.
"""

from __future__ import annotations

import random
from decimal import Decimal

import pytest

from soccer_quant.models.scoreline_matrix import build

_SEED = 20260804
_TRIALS = 200


def _random_inputs(rng: random.Random) -> tuple[float, float, float]:
    """A plausible (lambda_home, lambda_away, rho) triple.

    Ranges are generous relative to real football expected-goals values
    (rarely above 4) and real fitted rho (rarely beyond +/-0.3), so this
    exercises the function well outside the narrow range any single
    hand-picked test uses without wandering into physically meaningless
    territory.
    """
    lambda_home = rng.uniform(0.1, 4.0)
    lambda_away = rng.uniform(0.1, 4.0)
    rho = rng.uniform(-0.3, 0.3)
    return lambda_home, lambda_away, rho


class TestScorelineMatrixInvariants:
    def test_grid_probabilities_always_sum_to_one(self) -> None:
        rng = random.Random(_SEED)
        for _ in range(_TRIALS):
            lambda_home, lambda_away, rho = _random_inputs(rng)
            matrix = build(lambda_home, lambda_away, rho=rho)
            assert sum(matrix.probabilities.values()) == pytest.approx(1.0, abs=1e-9)

    def test_every_cell_probability_is_within_zero_one(self) -> None:
        rng = random.Random(_SEED)
        for _ in range(_TRIALS):
            lambda_home, lambda_away, rho = _random_inputs(rng)
            matrix = build(lambda_home, lambda_away, rho=rho)
            for probability in matrix.probabilities.values():
                assert 0.0 <= probability <= 1.0

    def test_home_draw_away_always_sum_to_one(self) -> None:
        rng = random.Random(_SEED)
        for _ in range(_TRIALS):
            lambda_home, lambda_away, rho = _random_inputs(rng)
            matrix = build(lambda_home, lambda_away, rho=rho)
            total = (
                matrix.home_win_probability + matrix.draw_probability + matrix.away_win_probability
            )
            assert total == pytest.approx(1.0, abs=1e-9)

    def test_over_and_under_never_exceed_the_grid_total(self) -> None:
        rng = random.Random(_SEED)
        for _ in range(_TRIALS):
            lambda_home, lambda_away, rho = _random_inputs(rng)
            matrix = build(lambda_home, lambda_away, rho=rho)
            over = matrix.over_probability(Decimal("2.5"))
            under = matrix.under_probability(Decimal("2.5"))
            assert over == pytest.approx(1.0 - under, abs=1e-9)
            assert 0.0 <= over <= 1.0
            assert 0.0 <= under <= 1.0

    def test_both_teams_to_score_probability_is_within_zero_one(self) -> None:
        rng = random.Random(_SEED)
        for _ in range(_TRIALS):
            lambda_home, lambda_away, rho = _random_inputs(rng)
            matrix = build(lambda_home, lambda_away, rho=rho)
            assert 0.0 <= matrix.both_teams_to_score_probability <= 1.0

    def test_a_higher_home_lambda_never_decreases_home_win_probability_at_rho_zero(
        self,
    ) -> None:
        # A monotonicity spot-check at rho=0 (plain independent Poisson,
        # where this must hold exactly): holding away's rate fixed,
        # increasing home's expected goals cannot make a home win less
        # likely.
        rng = random.Random(_SEED)
        for _ in range(_TRIALS):
            lambda_away = rng.uniform(0.1, 4.0)
            lower = rng.uniform(0.1, 2.0)
            higher = lower + rng.uniform(0.01, 2.0)
            weaker = build(lower, lambda_away, rho=0.0)
            stronger = build(higher, lambda_away, rho=0.0)
            assert stronger.home_win_probability >= weaker.home_win_probability - 1e-9

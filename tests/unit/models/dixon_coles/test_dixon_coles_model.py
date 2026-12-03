"""Tests for soccer_quant.models.dixon_coles.model.

Three kinds of evidence, per docs/ARCHITECTURE.md §8.5's "running and
returning a number is not evidence of correctness":

1. `tau` is checked against Dixon & Coles (1997)'s published closed-form
   equations directly — an exact, citable reference.
2. `fit` is checked by recovering known ground-truth parameters from
   synthetic data generated from them (a fixed random seed makes this fully
   deterministic) — full reproduction of the original paper's fitted values
   is not possible without its non-public dataset, so this is the
   equivalent standard of evidence applied to data this suite can generate.
3. Plain unit tests of the pieces in between (`time_decay_weight`,
   `expected_goals`, `fit`'s error/determinism behaviour).
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.data.feature_store.features.league_history import LeagueMatch
from soccer_quant.models.dixon_coles.model import (
    DixonColesParameters,
    _neg_log_likelihood,
    _neg_log_likelihood_and_gradient,
    fit,
    tau,
    time_decay_weight,
)
from soccer_quant.models.poisson.distribution import poisson_pmf


class TestTau:
    """Dixon & Coles (1997), eq. 5, checked cell by cell."""

    def test_zero_zero(self) -> None:
        lam, mu, rho = 1.4, 0.9, -0.1
        assert tau(0, 0, lam, mu, rho) == pytest.approx(1.0 - lam * mu * rho)

    def test_zero_one(self) -> None:
        lam, mu, rho = 1.4, 0.9, -0.1
        assert tau(0, 1, lam, mu, rho) == pytest.approx(1.0 + lam * rho)

    def test_one_zero(self) -> None:
        lam, mu, rho = 1.4, 0.9, -0.1
        assert tau(1, 0, lam, mu, rho) == pytest.approx(1.0 + mu * rho)

    def test_one_one(self) -> None:
        lam, mu, rho = 1.4, 0.9, -0.1
        assert tau(1, 1, lam, mu, rho) == pytest.approx(1.0 - rho)

    @pytest.mark.parametrize(("x", "y"), [(2, 0), (0, 2), (2, 1), (1, 2), (3, 3), (5, 0)])
    def test_every_other_scoreline_is_unadjusted(self, x: int, y: int) -> None:
        assert tau(x, y, 1.4, 0.9, -0.2) == 1.0

    def test_rho_zero_reduces_to_independence_everywhere(self) -> None:
        # With rho = 0, tau must be 1.0 for every cell, including the four
        # normally-adjusted ones - the correction vanishes entirely.
        for x, y in [(0, 0), (0, 1), (1, 0), (1, 1)]:
            assert tau(x, y, 1.4, 0.9, 0.0) == pytest.approx(1.0)


class TestTimeDecayWeight:
    def test_zero_days_since_has_full_weight(self) -> None:
        assert time_decay_weight(0.0, xi=0.0018) == pytest.approx(1.0)

    def test_weight_decreases_with_age(self) -> None:
        recent = time_decay_weight(10.0, xi=0.0018)
        older = time_decay_weight(365.0, xi=0.0018)
        assert older < recent

    def test_zero_xi_never_decays(self) -> None:
        assert time_decay_weight(10_000.0, xi=0.0) == pytest.approx(1.0)

    def test_negative_days_since_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            time_decay_weight(-1.0, xi=0.0018)


class TestExpectedGoals:
    def test_combines_attack_defence_and_home_advantage(self) -> None:
        home = derive_canonical_id(EntityType.TEAM, "Arsenal")
        away = derive_canonical_id(EntityType.TEAM, "Chelsea")
        params = DixonColesParameters(
            attack={home: 0.3, away: -0.1},
            defence={home: -0.2, away: 0.1},
            home_advantage=0.25,
            rho=-0.1,
        )

        lambda_home, lambda_away = params.expected_goals(home, away)

        assert lambda_home == pytest.approx(np.exp(0.3 + 0.1 + 0.25))
        assert lambda_away == pytest.approx(np.exp(-0.1 + -0.2))

    def test_unseen_team_falls_back_to_average_strength(self) -> None:
        known = derive_canonical_id(EntityType.TEAM, "Arsenal")
        unseen = derive_canonical_id(EntityType.TEAM, "Newly Promoted FC")
        params = DixonColesParameters(
            attack={known: 0.0}, defence={known: 0.0}, home_advantage=0.3, rho=-0.1
        )

        lambda_home, lambda_away = params.expected_goals(unseen, unseen)

        assert lambda_home == pytest.approx(np.exp(0.3))
        assert lambda_away == pytest.approx(1.0)


class TestNegLogLikelihoodTauFloor:
    """`_neg_log_likelihood` is private, but the tau-floor guard it applies
    (a large home-advantage combined with a large rho can drive `tau(0, 0,
    ...)` negative) is only reachable at points `scipy.optimize` may
    transiently visit while searching, not at any point `fit` itself
    settles on — so it is exercised directly here rather than indirectly
    through a `fit` call that cannot reliably force the optimizer through
    it.
    """

    def test_a_theta_driving_tau_non_positive_does_not_raise(self) -> None:
        theta = np.array([0.0, 2.0, 0.95])  # defence=0.0, home_advantage=2.0, rho=0.95

        value = _neg_log_likelihood(
            theta,
            [0],
            [0],
            [0],
            [0],
            [1.0],
            1,
        )

        assert math.isfinite(value)


class TestVectorizedNegLogLikelihood:
    """`fit` optimizes `_neg_log_likelihood_and_gradient`; the scalar
    `_neg_log_likelihood` is kept as the readable reference it must agree
    with exactly, and its analytic gradient must match finite differences."""

    @staticmethod
    def _problem(
        seed: int,
    ) -> tuple[np.ndarray, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray], int]:
        rng = np.random.default_rng(seed)
        n_teams, n_matches = 6, 300
        home = rng.integers(0, n_teams, n_matches)
        away = (home + rng.integers(1, n_teams, n_matches)) % n_teams
        # Small goal counts so every tau-adjusted cell is well represented.
        home_goals = rng.poisson(1.3, n_matches)
        away_goals = rng.poisson(1.0, n_matches)
        weights = rng.uniform(0.2, 1.0, n_matches)
        theta = rng.normal(0.0, 0.3, 2 * n_teams + 1)
        theta[-1] = -0.08  # rho
        return theta, (home, away, home_goals, away_goals, weights), n_teams

    @pytest.mark.parametrize("seed", [0, 1, 2])
    def test_value_matches_the_scalar_reference(self, seed: int) -> None:
        theta, data, n_teams = self._problem(seed)
        h, a, x, y, w = data
        expected = _neg_log_likelihood(theta, list(h), list(a), list(x), list(y), list(w), n_teams)
        value, _ = _neg_log_likelihood_and_gradient(theta, *data, n_teams)
        assert value == pytest.approx(expected, rel=1e-10)

    @pytest.mark.parametrize("seed", [0, 1, 2])
    def test_gradient_matches_finite_differences(self, seed: int) -> None:
        theta, data, n_teams = self._problem(seed)
        _, gradient = _neg_log_likelihood_and_gradient(theta, *data, n_teams)
        step = 1e-6
        numeric = np.empty_like(theta)
        for i in range(theta.size):
            up, down = theta.copy(), theta.copy()
            up[i] += step
            down[i] -= step
            numeric[i] = (
                _neg_log_likelihood_and_gradient(up, *data, n_teams)[0]
                - _neg_log_likelihood_and_gradient(down, *data, n_teams)[0]
            ) / (2 * step)
        np.testing.assert_allclose(gradient, numeric, rtol=1e-5, atol=1e-5)

    def test_the_tau_floor_zeroes_its_gradient_contribution(self) -> None:
        theta = np.array([0.0, 2.0, 0.95])
        zero = np.array([0])
        value, gradient = _neg_log_likelihood_and_gradient(
            theta, zero, zero, zero, zero, np.array([1.0]), 1
        )
        assert math.isfinite(value)
        assert np.all(np.isfinite(gradient))


def _match(
    home: CanonicalId, away: CanonicalId, home_goals: int, away_goals: int, kickoff: datetime
) -> LeagueMatch:
    return LeagueMatch(
        fixture_id=derive_canonical_id(
            EntityType.FIXTURE, str(home), str(away), kickoff.isoformat()
        ),
        home_team_id=home,
        away_team_id=away,
        home_goals=home_goals,
        away_goals=away_goals,
        kickoff_utc=kickoff,
    )


class TestFitErrorsAndDeterminism:
    def test_empty_match_history_raises(self) -> None:
        with pytest.raises(DomainError):
            fit([], decay_reference=datetime(2026, 1, 1, tzinfo=UTC))

    def test_fit_is_deterministic(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        chelsea = derive_canonical_id(EntityType.TEAM, "Chelsea")
        liverpool = derive_canonical_id(EntityType.TEAM, "Liverpool")
        t0 = datetime(2026, 1, 1, tzinfo=UTC)
        matches = [
            _match(arsenal, chelsea, 2, 1, t0),
            _match(chelsea, liverpool, 0, 2, t0 + timedelta(days=7)),
            _match(liverpool, arsenal, 1, 1, t0 + timedelta(days=14)),
            _match(arsenal, liverpool, 3, 0, t0 + timedelta(days=21)),
        ]
        decay_reference = t0 + timedelta(days=28)

        first = fit(matches, decay_reference=decay_reference)
        second = fit(matches, decay_reference=decay_reference)

        assert first.home_advantage == second.home_advantage
        assert first.rho == second.rho
        assert dict(first.attack) == dict(second.attack)
        assert dict(first.defence) == dict(second.defence)

    def test_the_deterministic_reference_team_has_attack_fixed_at_zero(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        chelsea = derive_canonical_id(EntityType.TEAM, "Chelsea")
        t0 = datetime(2026, 1, 1, tzinfo=UTC)
        matches = [
            _match(arsenal, chelsea, 2, 1, t0),
            _match(chelsea, arsenal, 0, 2, t0 + timedelta(days=7)),
        ]
        reference_team = min(arsenal, chelsea)

        result = fit(matches, decay_reference=t0 + timedelta(days=14))

        assert result.attack[reference_team] == 0.0


class TestFitRecoversKnownParameters:
    """Generate synthetic matches from known attack/defence/home-advantage/
    rho parameters (sampling from the exact Dixon-Coles joint distribution,
    not plain independent Poisson, so rho leaves a genuine signal in the
    data) and check `fit` recovers something close to them.

    A fixed `numpy` seed makes this fully deterministic. Tolerances are set
    with headroom above the deviation actually observed at this sample size
    (checked by hand while writing this test), not tuned to just barely
    pass — the point is to catch a wrong sign, a swapped attack/defence
    term, or a badly broken optimizer, not to assert exact recovery from a
    necessarily finite, noisy sample (docs/ARCHITECTURE.md §8.4).
    """

    def test_recovers_attack_defence_home_advantage_and_rho(self) -> None:
        rng = np.random.default_rng(42)

        team_names = ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot"]
        ids = {name: derive_canonical_id(EntityType.TEAM, name) for name in team_names}
        sorted_ids = sorted(ids.values())

        true_attack_by_index = [0.0, 0.35, 0.15, -0.05, -0.20, -0.10]
        true_defence_by_index = [-0.25, -0.05, 0.10, 0.20, 0.00, 0.15]
        true_attack = dict(zip(sorted_ids, true_attack_by_index, strict=True))
        true_defence = dict(zip(sorted_ids, true_defence_by_index, strict=True))
        true_home_advantage = 0.25
        true_rho = -0.12

        max_goals = 10
        grid = [(x, y) for x in range(max_goals) for y in range(max_goals)]

        def sample_score(lambda_home: float, lambda_away: float) -> tuple[int, int]:
            weights = np.array(
                [
                    tau(x, y, lambda_home, lambda_away, true_rho)
                    * poisson_pmf(x, lambda_home)
                    * poisson_pmf(y, lambda_away)
                    for x, y in grid
                ]
            )
            weights = np.clip(weights, 0, None)
            probabilities = weights / weights.sum()
            index = int(rng.choice(len(grid), p=probabilities))
            return grid[index]

        matches: list[LeagueMatch] = []
        start = datetime(2024, 8, 1, tzinfo=UTC)
        day = 0
        for _round in range(20):
            for home_name in team_names:
                for away_name in team_names:
                    if home_name == away_name:
                        continue
                    home_id, away_id = ids[home_name], ids[away_name]
                    lambda_home = float(
                        np.exp(true_attack[home_id] + true_defence[away_id] + true_home_advantage)
                    )
                    lambda_away = float(np.exp(true_attack[away_id] + true_defence[home_id]))
                    home_goals, away_goals = sample_score(lambda_home, lambda_away)
                    matches.append(
                        _match(
                            home_id, away_id, home_goals, away_goals, start + timedelta(days=day)
                        )
                    )
                    day += 1

        result = fit(matches, decay_reference=start + timedelta(days=day + 1), xi=0.0)

        assert result.home_advantage == pytest.approx(true_home_advantage, abs=0.15)
        assert result.rho == pytest.approx(true_rho, abs=0.15)
        for team_id, true_value in true_attack.items():
            assert result.attack[team_id] == pytest.approx(true_value, abs=0.25)
        for team_id, true_value in true_defence.items():
            assert result.defence[team_id] == pytest.approx(true_value, abs=0.25)

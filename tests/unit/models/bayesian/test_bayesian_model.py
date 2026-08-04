"""Tests for soccer_quant.models.bayesian.model.

Three kinds of evidence, per docs/ARCHITECTURE.md §8.5's "running and
returning a number is not evidence of correctness" — the same standard
`test_dixon_coles_model.py` applies:

1. `BayesianHierarchicalPoissonPosterior`'s own arithmetic (posterior means,
   `expected_goals`/`expected_goals_samples`, unseen-team fallback, shape
   validation) is checked against hand-built posterior samples — no MCMC
   involved, so these run instantly.
2. `fit` is checked by recovering the *direction* of known ground-truth
   parameters from synthetic data (a fixed seed makes this deterministic),
   the same standard `dixon_coles.model.fit`'s suite applies — with a
   correspondingly wider tolerance, since partial pooling deliberately
   shrinks estimates toward the pool mean rather than reproducing them
   exactly (`model.py`'s own docstring explains why).
3. A dedicated shrinkage test proves the actual point of this milestone
   (§8.4): a team with little data pools more strongly toward the shared
   mean than a team with abundant data carrying the same true signal.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.data.feature_store.features.league_history import LeagueMatch
from soccer_quant.models.bayesian.model import (
    BayesianHierarchicalPoissonPosterior,
    fit,
)

_SMALL_SAMPLE_KWARGS = {"draws": 200, "tune": 200, "chains": 2, "cores": 1}
"""Sampler settings for tests that only need `fit` to run and produce a
valid posterior, not a well-converged one -- kept small so the suite stays
fast. `TestFitRecoversKnownParameters` and `TestPartialPooling` use larger
settings, since those tests draw a substantive conclusion from the
posterior's actual values.
"""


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


def _posterior(
    team_ids: tuple[CanonicalId, ...],
    attack_samples: list[list[float]],
    defence_samples: list[list[float]],
    home_advantage_samples: list[float],
    *,
    attack_pool_sd: float = 0.3,
    defence_pool_sd: float = 0.3,
) -> BayesianHierarchicalPoissonPosterior:
    """Hand-build a posterior from explicit sample arrays -- for testing
    `BayesianHierarchicalPoissonPosterior`'s own arithmetic without paying
    for an MCMC fit."""
    return BayesianHierarchicalPoissonPosterior(
        team_ids=team_ids,
        attack_samples=np.array(attack_samples, dtype=np.float64),
        defence_samples=np.array(defence_samples, dtype=np.float64),
        home_advantage_samples=np.array(home_advantage_samples, dtype=np.float64),
        attack_pool_sd=attack_pool_sd,
        defence_pool_sd=defence_pool_sd,
    )


class TestPosteriorConstruction:
    def test_mismatched_attack_samples_shape_is_rejected(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        chelsea = derive_canonical_id(EntityType.TEAM, "Chelsea")
        with pytest.raises(DomainError, match="attack_samples"):
            BayesianHierarchicalPoissonPosterior(
                team_ids=(arsenal, chelsea),
                attack_samples=np.zeros((3, 1)),  # wrong team axis: 1, not 2
                defence_samples=np.zeros((3, 2)),
                home_advantage_samples=np.zeros(3),
                attack_pool_sd=0.3,
                defence_pool_sd=0.3,
            )

    def test_mismatched_defence_samples_shape_is_rejected(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        chelsea = derive_canonical_id(EntityType.TEAM, "Chelsea")
        with pytest.raises(DomainError, match="defence_samples"):
            BayesianHierarchicalPoissonPosterior(
                team_ids=(arsenal, chelsea),
                attack_samples=np.zeros((3, 2)),
                defence_samples=np.zeros((4, 2)),  # wrong sample axis: 4, not 3
                home_advantage_samples=np.zeros(3),
                attack_pool_sd=0.3,
                defence_pool_sd=0.3,
            )

    def test_a_shape_consistent_posterior_constructs_cleanly(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        posterior = _posterior((arsenal,), [[0.1], [0.2], [0.3]], [[0.0], [0.0], [0.0]], [0.2] * 3)
        assert posterior.n_samples == 3


class TestPosteriorMeans:
    def test_attack_and_defence_are_the_per_team_sample_means(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        chelsea = derive_canonical_id(EntityType.TEAM, "Chelsea")
        posterior = _posterior(
            (arsenal, chelsea),
            attack_samples=[[0.2, -0.4], [0.4, -0.2]],
            defence_samples=[[0.0, 0.1], [0.0, 0.3]],
            home_advantage_samples=[0.2, 0.3],
        )

        assert posterior.attack[arsenal] == pytest.approx(0.3)
        assert posterior.attack[chelsea] == pytest.approx(-0.3)
        assert posterior.defence[arsenal] == pytest.approx(0.0)
        assert posterior.defence[chelsea] == pytest.approx(0.2)

    def test_home_advantage_is_the_sample_mean(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        posterior = _posterior((arsenal,), [[0.0], [0.0]], [[0.0], [0.0]], [0.1, 0.3])

        assert posterior.home_advantage == pytest.approx(0.2)


class TestExpectedGoals:
    def test_combines_attack_defence_and_home_advantage(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        chelsea = derive_canonical_id(EntityType.TEAM, "Chelsea")
        posterior = _posterior(
            (arsenal, chelsea),
            attack_samples=[[0.3, -0.1]],
            defence_samples=[[-0.2, 0.15]],
            home_advantage_samples=[0.25],
        )

        lambda_home, lambda_away = posterior.expected_goals(arsenal, chelsea)

        assert lambda_home == pytest.approx(np.exp(0.3 + 0.15 + 0.25))
        assert lambda_away == pytest.approx(np.exp(-0.1 + -0.2))

    def test_unseen_team_falls_back_to_average_strength(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        unseen = derive_canonical_id(EntityType.TEAM, "Newly Promoted")
        posterior = _posterior((arsenal,), [[0.4]], [[-0.2]], [0.2])

        lambda_home, lambda_away = posterior.expected_goals(unseen, arsenal)

        # Unseen home side: attack=0.0, defence=0.0 on its own axes.
        assert lambda_home == pytest.approx(np.exp(0.0 + -0.2 + 0.2))
        assert lambda_away == pytest.approx(np.exp(0.4 + 0.0))

    def test_two_unseen_teams_reduce_to_home_advantage_alone(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        home_unseen = derive_canonical_id(EntityType.TEAM, "Home Unseen")
        away_unseen = derive_canonical_id(EntityType.TEAM, "Away Unseen")
        posterior = _posterior((arsenal,), [[0.4]], [[-0.2]], [0.2])

        lambda_home, lambda_away = posterior.expected_goals(home_unseen, away_unseen)

        assert lambda_home == pytest.approx(np.exp(0.2))
        assert lambda_away == pytest.approx(1.0)


class TestExpectedGoalsSamples:
    def test_returns_one_sample_per_posterior_draw(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        chelsea = derive_canonical_id(EntityType.TEAM, "Chelsea")
        posterior = _posterior(
            (arsenal, chelsea),
            attack_samples=[[0.3, -0.1], [0.2, -0.2]],
            defence_samples=[[-0.2, 0.1], [-0.1, 0.2]],
            home_advantage_samples=[0.25, 0.15],
        )

        lambda_home, lambda_away = posterior.expected_goals_samples(arsenal, chelsea)

        assert lambda_home.shape == (2,)
        assert lambda_away.shape == (2,)
        assert lambda_home[0] == pytest.approx(np.exp(0.3 + 0.1 + 0.25))
        assert lambda_home[1] == pytest.approx(np.exp(0.2 + 0.2 + 0.15))

    def test_the_sample_mean_agrees_with_the_point_estimate_direction(self) -> None:
        # Not an exact equality -- expected_goals exponentiates the *mean*
        # of attack/defence/home_advantage, expected_goals_samples takes
        # the *mean of the exponentiated* combination, and exp is convex
        # (Jensen's inequality), so the two are only approximately equal.
        # What must hold is that they are close and on the same side of 1.0.
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        chelsea = derive_canonical_id(EntityType.TEAM, "Chelsea")
        posterior = _posterior(
            (arsenal, chelsea),
            attack_samples=[[0.30, -0.10], [0.32, -0.08], [0.28, -0.12]],
            defence_samples=[[-0.2, 0.1], [-0.18, 0.12], [-0.22, 0.08]],
            home_advantage_samples=[0.25, 0.26, 0.24],
        )

        point_home, point_away = posterior.expected_goals(arsenal, chelsea)
        sample_home, sample_away = posterior.expected_goals_samples(arsenal, chelsea)

        assert sample_home.mean() == pytest.approx(point_home, rel=0.05)
        assert sample_away.mean() == pytest.approx(point_away, rel=0.05)

    def test_unseen_team_contributes_zero_on_both_axes_for_every_sample(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        unseen = derive_canonical_id(EntityType.TEAM, "Newly Promoted")
        posterior = _posterior((arsenal,), [[0.4], [0.5]], [[-0.2], [-0.1]], [0.2, 0.3])

        lambda_home, lambda_away = posterior.expected_goals_samples(unseen, arsenal)

        expected_home = np.exp(np.array([0.0, 0.0]) + np.array([-0.2, -0.1]) + np.array([0.2, 0.3]))
        assert lambda_home == pytest.approx(expected_home)
        assert lambda_away == pytest.approx(np.exp([0.4, 0.5]))


class TestFitErrorsAndDeterminism:
    def test_empty_match_history_raises(self) -> None:
        with pytest.raises(DomainError):
            fit([])

    def test_fit_is_deterministic_given_the_same_seed(self) -> None:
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

        first = fit(matches, random_seed=123, **_SMALL_SAMPLE_KWARGS)
        second = fit(matches, random_seed=123, **_SMALL_SAMPLE_KWARGS)

        assert first.home_advantage == second.home_advantage
        assert dict(first.attack) == dict(second.attack)
        assert dict(first.defence) == dict(second.defence)
        assert np.array_equal(first.attack_samples, second.attack_samples)

    def test_every_team_appearing_in_matches_receives_a_posterior(self) -> None:
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        chelsea = derive_canonical_id(EntityType.TEAM, "Chelsea")
        t0 = datetime(2026, 1, 1, tzinfo=UTC)
        matches = [_match(arsenal, chelsea, 2, 1, t0)]

        result = fit(matches, random_seed=1, **_SMALL_SAMPLE_KWARGS)

        assert set(result.team_ids) == {arsenal, chelsea}
        assert result.attack_samples.shape == (
            _SMALL_SAMPLE_KWARGS["draws"] * _SMALL_SAMPLE_KWARGS["chains"],
            2,
        )

    def test_an_unreasonably_low_divergence_tolerance_raises(self) -> None:
        # A real, healthy fit still produces at least a small number of
        # divergent transitions from time to time; demanding *zero*
        # tolerance is guaranteed to be stricter than any actual run,
        # proving the convergence guard's raising path fires rather than
        # only existing on paper (dixon_coles.fit's `result.success` check
        # and elo_baseline.fit's identical one are both structurally
        # untestable the same way real non-convergence would be, and are
        # marked `# pragma: no cover` for it; this guard is exercisable
        # instead by tightening its own threshold, not by manufacturing
        # pathological input).
        arsenal = derive_canonical_id(EntityType.TEAM, "Arsenal")
        chelsea = derive_canonical_id(EntityType.TEAM, "Chelsea")
        liverpool = derive_canonical_id(EntityType.TEAM, "Liverpool")
        t0 = datetime(2026, 1, 1, tzinfo=UTC)
        matches = [
            _match(arsenal, chelsea, 2, 1, t0),
            _match(chelsea, liverpool, 0, 2, t0 + timedelta(days=7)),
            _match(liverpool, arsenal, 1, 1, t0 + timedelta(days=14)),
        ]

        with pytest.raises(DomainError, match="did not converge"):
            fit(
                matches,
                random_seed=1,
                max_divergent_fraction=-1.0,
                **_SMALL_SAMPLE_KWARGS,
            )


class TestFitRecoversKnownParameters:
    """Generate synthetic matches from known attack/defence/home-advantage
    parameters and check `fit` recovers their *direction* -- see the module
    docstring for why partial pooling rules out demanding exact recovery,
    the same evidentiary bar `dixon_coles.model`'s own suite applies
    (docs/ARCHITECTURE.md §8.5), adapted for what a hierarchical model
    actually promises.

    A fixed `numpy` seed and a fixed sampler `random_seed` make this fully
    deterministic.
    """

    def test_recovers_the_sign_and_ranking_of_attack_defence_and_home_advantage(self) -> None:
        rng = np.random.default_rng(42)

        team_names = ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot"]
        ids = {name: derive_canonical_id(EntityType.TEAM, name) for name in team_names}

        true_attack = {
            ids["Alpha"]: 0.40,
            ids["Bravo"]: 0.15,
            ids["Charlie"]: 0.05,
            ids["Delta"]: -0.05,
            ids["Echo"]: -0.20,
            ids["Foxtrot"]: -0.35,
        }
        true_defence = {
            ids["Alpha"]: -0.25,
            ids["Bravo"]: -0.05,
            ids["Charlie"]: 0.05,
            ids["Delta"]: 0.10,
            ids["Echo"]: 0.15,
            ids["Foxtrot"]: 0.00,
        }
        true_home_advantage = 0.25

        matches: list[LeagueMatch] = []
        start = datetime(2024, 8, 1, tzinfo=UTC)
        day = 0
        for _round in range(6):
            for home_name in team_names:
                for away_name in team_names:
                    if home_name == away_name:
                        continue
                    home_id, away_id = ids[home_name], ids[away_name]
                    lambda_home = np.exp(
                        true_attack[home_id] + true_defence[away_id] + true_home_advantage
                    )
                    lambda_away = np.exp(true_attack[away_id] + true_defence[home_id])
                    matches.append(
                        _match(
                            home_id,
                            away_id,
                            int(rng.poisson(lambda_home)),
                            int(rng.poisson(lambda_away)),
                            start + timedelta(days=day),
                        )
                    )
                    day += 1

        result = fit(matches, draws=500, tune=500, chains=4, cores=1, random_seed=7)

        # Direction: home advantage is recovered as positive.
        assert result.home_advantage > 0.0

        # Ranking: Alpha's attack strength is fitted highest, Foxtrot's
        # lowest -- the ordering the generating parameters have, even
        # though pooling shrinks every individual value toward zero.
        attack_order = sorted(team_names, key=lambda name: result.attack[ids[name]])
        assert attack_order[0] == "Foxtrot"
        assert attack_order[-1] == "Alpha"

        # Alpha's defence (the best, most negative) is fitted lower than
        # Echo's (the worst, most positive).
        assert result.defence[ids["Alpha"]] < result.defence[ids["Echo"]]

        # Pooling is genuine, not vacuous: the fitted hyperparameters are
        # strictly positive, and no individual team's magnitude wildly
        # exceeds what a 0.5-scale HalfNormal prior on the pooling sd
        # would plausibly support.
        assert result.attack_pool_sd > 0.0
        assert all(abs(value) < 1.0 for value in result.attack.values())


class TestPartialPooling:
    """The actual point of this milestone (§8.4): a team with little data
    should pool more strongly toward the shared mean than a team with
    abundant data carrying the *same* true signal -- shrinkage is a
    function of how much evidence a team's own matches provide, not a
    fixed discount applied to everyone alike.
    """

    def test_a_data_poor_team_shrinks_more_than_a_data_rich_team_with_the_same_true_signal(
        self,
    ) -> None:
        rng = np.random.default_rng(7)

        core_names = ["Core0", "Core1", "Core2", "Core3", "Core4"]
        core_ids = {name: derive_canonical_id(EntityType.TEAM, name) for name in core_names}
        data_poor = derive_canonical_id(EntityType.TEAM, "DataPoor")

        # Core0 and DataPoor share the same true attack strength; Core0
        # gets a full round-robin's worth of matches, DataPoor gets two.
        true_attack = {
            core_ids["Core0"]: 0.4,
            core_ids["Core1"]: 0.1,
            core_ids["Core2"]: -0.1,
            core_ids["Core3"]: -0.2,
            core_ids["Core4"]: -0.2,
            data_poor: 0.4,
        }
        true_defence = dict.fromkeys([*core_ids.values(), data_poor], 0.0)
        true_home_advantage = 0.2

        def sample_score(home_id: CanonicalId, away_id: CanonicalId) -> tuple[int, int]:
            lambda_home = np.exp(true_attack[home_id] + true_defence[away_id] + true_home_advantage)
            lambda_away = np.exp(true_attack[away_id] + true_defence[home_id])
            return int(rng.poisson(lambda_home)), int(rng.poisson(lambda_away))

        start = datetime(2026, 1, 1, tzinfo=UTC)
        matches: list[LeagueMatch] = []
        day = 0
        for home_name in core_names:
            for away_name in core_names:
                if home_name == away_name:
                    continue
                home_id, away_id = core_ids[home_name], core_ids[away_name]
                home_goals, away_goals = sample_score(home_id, away_id)
                matches.append(
                    _match(home_id, away_id, home_goals, away_goals, start + timedelta(days=day))
                )
                day += 1

        # DataPoor: exactly two matches, one home and one away.
        home_goals, away_goals = sample_score(data_poor, core_ids["Core2"])
        matches.append(
            _match(
                data_poor, core_ids["Core2"], home_goals, away_goals, start + timedelta(days=day)
            )
        )
        day += 1
        home_goals, away_goals = sample_score(core_ids["Core3"], data_poor)
        matches.append(
            _match(
                core_ids["Core3"], data_poor, home_goals, away_goals, start + timedelta(days=day)
            )
        )

        result = fit(matches, draws=500, tune=500, chains=4, cores=1, random_seed=1)

        core0_attack = result.attack[core_ids["Core0"]]
        data_poor_attack = result.attack[data_poor]

        # Both teams' posteriors are pulled toward the pool mean (0.0) from
        # their shared true value of 0.4; DataPoor, with far less evidence
        # of its own, is pulled further -- its fitted magnitude is smaller.
        assert 0.0 < data_poor_attack < core0_attack

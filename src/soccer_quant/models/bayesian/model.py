"""Bayesian hierarchical Poisson with partial pooling of team attack/defence
strengths, fit via PyMC's NUTS sampler.

docs/ARCHITECTURE.md §6: "partial pooling of team attack/defense strengths
across teams and leagues, fit via MCMC (PyMC). This directly addresses the
small-sample problem in §8.4: early-season team ratings are unreliable
under a flat model, and hierarchical pooling shrinks them toward
league-level priors. It also produces a full posterior, giving calibrated
uncertainty that fractional Kelly sizing needs (§7)."

Pooling here is across teams within one fit — the same
`matches: Sequence[LeagueMatch]` shape `models.poisson` and
`models.dixon_coles` already share, one competition/season fit — not yet
across leagues. M3 scoped ingestion to a single league (the Premier
League), so there is no second league's data to pool against; building a
cross-league grouping level with nothing to validate it against would be
exactly the ahead-of-need work `ARCHITECTURE.md` §8.2 warns against. The
pooling hyperparameters below (`attack_pool_sd`, `defence_pool_sd`) are
already estimated from data rather than fixed, so a `league_id` grouping
level, when a second league arrives, adds one more layer of shrinkage
above them rather than requiring this module to be restructured.

Model, per match between home team h and away team a:

    attack_pool_sd  ~ HalfNormal(0.5)
    defence_pool_sd ~ HalfNormal(0.5)
    attack[i]  = attack_raw[i]  * attack_pool_sd,   attack_raw[i]  ~ Normal(0, 1)
    defence[i] = defence_raw[i] * defence_pool_sd,  defence_raw[i] ~ Normal(0, 1)
    home_advantage  ~ Normal(0.2, 0.5)
    lambda_home = exp(attack[h] + defence[a] + home_advantage)
    lambda_away = exp(attack[a] + defence[h])
    home_goals ~ Poisson(lambda_home)
    away_goals ~ Poisson(lambda_away)

Non-centered parameterization (`attack[i] = attack_raw[i] * attack_pool_sd`
rather than `attack[i] ~ Normal(0, attack_pool_sd)` directly) is the
standard fix for the funnel-shaped posterior geometry hierarchical models
are prone to when the pooling standard deviation is not tightly constrained
by data (Betancourt & Girolami 2013) — NUTS samples the reparameterized
model without the divergences a centered version tends to produce.

Identifiability: unlike `models.dixon_coles.fit`'s frequentist MLE, which
resolves the attack/defence scale ambiguity by fixing one team's attack at
zero, this model resolves it through the *prior* — every team's
`attack_raw`/`defence_raw` is drawn from a zero-mean Normal, which anchors
both axes at zero without arbitrarily privileging one team. This is the
standard Bayesian resolution of the same non-identifiability
`dixon_coles.model`'s own docstring explains for the frequentist case.

Evidentiary bar (`ARCHITECTURE.md` §8.5): `fit` is validated by recovering
the *direction and relative ordering* of known ground-truth parameters from
synthetic data, the same standard `dixon_coles.model.fit`'s own test suite
applies — not exact recovery, since partial pooling deliberately shrinks
estimates toward the pool mean at small sample sizes, and a tolerance tight
enough to demand otherwise would be testing against behaviour this model
exists to have.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import exp
from types import MappingProxyType

import numpy as np
import pymc as pm
from numpy.typing import NDArray

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.data.feature_store.features.league_history import LeagueMatch

_ATTACK_POOL_SD_PRIOR = 0.5
_DEFENCE_POOL_SD_PRIOR = 0.5
"""Weakly informative `HalfNormal` scale for the two pooling
hyperparameters. 0.5 on the log-goal-rate scale lets team attack/defence
plausibly range roughly +/-1.0 (a ~2.7x rate multiplier) within two pooling
standard deviations, wide enough not to fight the data while still being
informative enough to stabilize sampling on a small per-team-season sample
(§8.4) — the same role `dixon_coles.DEFAULT_XI` plays as a documented,
tunable starting point rather than a claimed-precise value.
"""

_HOME_ADVANTAGE_PRIOR_MEAN = 0.2
_HOME_ADVANTAGE_PRIOR_SD = 0.5
"""A weakly informative prior centred on a plausible positive home
advantage (consistent with `dixon_coles.fit`'s own home-advantage starting
guess), wide enough for the data to dominate the posterior at
season-scale match counts."""

_DEFAULT_MAX_DIVERGENT_FRACTION = 0.05
"""The largest fraction of post-tuning draws allowed to diverge before
`fit` treats the sample as untrustworthy and raises. NUTS divergences
signal the sampler failed to explore part of the posterior accurately —
the MCMC analogue of `dixon_coles.fit`'s `result.success` check on its
optimizer, and `elo_baseline.fit`'s identical one. A handful of divergences
on an otherwise healthy run is common and not itself disqualifying; a
substantial fraction is not.
"""


@dataclass(frozen=True, slots=True)
class BayesianHierarchicalPoissonPosterior:
    """A fitted Bayesian hierarchical Poisson model: full posterior samples
    of each team's attack/defence strength and the shared home-advantage,
    plus the two pooling hyperparameters' posterior means.

    Posterior samples, not just point summaries, are kept — §6's stated
    reason this model exists at all ("a full posterior, giving calibrated
    uncertainty that fractional Kelly sizing needs") is only true if the
    samples survive past `fit`. `expected_goals` still exposes a single
    point estimate (the posterior mean) so this model composes with
    `scoreline_matrix.build` and `models.evaluation` exactly like
    `PoissonModel`/`DixonColesParameters`; `expected_goals_samples` is the
    uncertainty-aware counterpart, for a future posterior-based staking
    policy (M12, ADR-0004) to consume without this model needing to be
    refit.
    """

    team_ids: tuple[CanonicalId, ...]
    """Ordering shared by every `_samples` array's team axis."""
    attack_samples: NDArray[np.float64]
    """Shape `(n_samples, len(team_ids))`."""
    defence_samples: NDArray[np.float64]
    """Shape `(n_samples, len(team_ids))`."""
    home_advantage_samples: NDArray[np.float64]
    """Shape `(n_samples,)`."""
    attack_pool_sd: float
    """Posterior mean of the attack pooling hyperparameter — how much
    shrinkage toward the pool mean the fitted data itself supports."""
    defence_pool_sd: float

    def __post_init__(self) -> None:
        n_teams = len(self.team_ids)
        n_samples = self.home_advantage_samples.shape[0]
        if self.attack_samples.shape != (n_samples, n_teams):
            raise DomainError(
                f"attack_samples shape {self.attack_samples.shape} does not match "
                f"(n_samples={n_samples}, n_teams={n_teams})"
            )
        if self.defence_samples.shape != (n_samples, n_teams):
            raise DomainError(
                f"defence_samples shape {self.defence_samples.shape} does not match "
                f"(n_samples={n_samples}, n_teams={n_teams})"
            )

    @property
    def n_samples(self) -> int:
        return int(self.home_advantage_samples.shape[0])

    @property
    def attack(self) -> Mapping[CanonicalId, float]:
        """Posterior mean attack strength per team (log scale)."""
        return MappingProxyType(
            {
                team_id: float(value)
                for team_id, value in zip(
                    self.team_ids, self.attack_samples.mean(axis=0), strict=True
                )
            }
        )

    @property
    def defence(self) -> Mapping[CanonicalId, float]:
        """Posterior mean defence strength per team (log scale)."""
        return MappingProxyType(
            {
                team_id: float(value)
                for team_id, value in zip(
                    self.team_ids, self.defence_samples.mean(axis=0), strict=True
                )
            }
        )

    @property
    def home_advantage(self) -> float:
        """Posterior mean home-advantage."""
        return float(self.home_advantage_samples.mean())

    def _team_index(self, team_id: CanonicalId) -> int | None:
        try:
            return self.team_ids.index(team_id)
        except ValueError:
            return None

    def expected_goals(
        self, home_team_id: CanonicalId, away_team_id: CanonicalId
    ) -> tuple[float, float]:
        """(lambda_home, lambda_away) point estimate for this fixture, from
        the posterior means — the same shape
        `DixonColesParameters.expected_goals`/`PoissonModel.expected_goals`
        return, so this model drops into `scoreline_matrix.build` and
        `models.evaluation` without either needing a Bayesian-specific case.

        A team absent from `team_ids` (unseen during fitting) is treated as
        exactly average on both axes — 0.0 on this model's log scale is the
        multiplicative identity, mirroring
        `models.poisson.model.NEUTRAL_STRENGTHS`'s and
        `DixonColesParameters.expected_goals`'s identical fallback.
        """
        attack = self.attack
        defence = self.defence
        attack_home = attack.get(home_team_id, 0.0)
        defence_home = defence.get(home_team_id, 0.0)
        attack_away = attack.get(away_team_id, 0.0)
        defence_away = defence.get(away_team_id, 0.0)
        lambda_home = exp(attack_home + defence_away + self.home_advantage)
        lambda_away = exp(attack_away + defence_home)
        return lambda_home, lambda_away

    def expected_goals_samples(
        self, home_team_id: CanonicalId, away_team_id: CanonicalId
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        """Full posterior draws of `(lambda_home, lambda_away)` for one
        fixture — one value per posterior sample, not summarized, so a
        caller can derive any interval or the full predictive distribution
        it needs, rather than only the point estimate `expected_goals`
        gives.

        A team unseen during fitting contributes 0.0 (the log-scale
        identity) on both axes for every sample, matching
        `expected_goals`'s fallback — see there for why average rather than
        excluded.
        """
        home_index = self._team_index(home_team_id)
        away_index = self._team_index(away_team_id)
        zeros = np.zeros(self.n_samples)
        attack_home = self.attack_samples[:, home_index] if home_index is not None else zeros
        defence_home = self.defence_samples[:, home_index] if home_index is not None else zeros
        attack_away = self.attack_samples[:, away_index] if away_index is not None else zeros
        defence_away = self.defence_samples[:, away_index] if away_index is not None else zeros

        lambda_home: NDArray[np.float64] = np.exp(
            attack_home + defence_away + self.home_advantage_samples
        )
        lambda_away: NDArray[np.float64] = np.exp(attack_away + defence_home)
        return lambda_home, lambda_away


def fit(
    matches: Sequence[LeagueMatch],
    *,
    draws: int = 1000,
    tune: int = 1000,
    chains: int = 4,
    cores: int = 1,
    random_seed: int | None = None,
    max_divergent_fraction: float = _DEFAULT_MAX_DIVERGENT_FRACTION,
) -> BayesianHierarchicalPoissonPosterior:
    """Fit the hierarchical Poisson model by MCMC (PyMC's NUTS sampler).

    Args:
        matches: Finished matches to fit on — same contract as
            `dixon_coles.fit`/`poisson.fit`: typically
            `data.feature_store.features.league_history.league_match_history`'s
            output for one competition/season as of some point-in-time
            cutoff. Every team appearing in `matches` receives a fitted
            posterior; other teams fall back to average strength at
            prediction time (`BayesianHierarchicalPoissonPosterior
            .expected_goals`).
        draws: Post-tuning posterior samples per chain.
        tune: Tuning (warm-up) steps per chain, discarded from the returned
            posterior.
        chains: Independent NUTS chains. More than one is what makes the
            divergence-rate check (and, for a caller, any rhat-based
            convergence diagnostic computed from the returned samples)
            meaningful.
        cores: Parallel worker processes for sampling. Defaults to `1`
            (sequential) rather than PyMC's own multi-core default —
            deterministic given `random_seed` and free of platform-specific
            multiprocessing start-method differences, at the cost of wall
            time on a large fit; a caller fitting at production scale may
            raise it.
        random_seed: Seeds the sampler for a reproducible fit given the
            same `matches` and configuration.
        max_divergent_fraction: See `_DEFAULT_MAX_DIVERGENT_FRACTION`.

    Returns:
        The fitted `BayesianHierarchicalPoissonPosterior`.

    Raises:
        DomainError: If `matches` is empty, or if divergent draws exceed
            `max_divergent_fraction` of the total.
    """
    if not matches:
        raise DomainError("cannot fit a Bayesian hierarchical Poisson model with no match history")

    team_ids = sorted(
        {match.home_team_id for match in matches} | {match.away_team_id for match in matches}
    )
    n_teams = len(team_ids)
    index = {team_id: i for i, team_id in enumerate(team_ids)}

    home_idx = np.array([index[match.home_team_id] for match in matches])
    away_idx = np.array([index[match.away_team_id] for match in matches])
    home_goals = np.array([match.home_goals for match in matches])
    away_goals = np.array([match.away_goals for match in matches])

    with pm.Model():
        attack_pool_sd = pm.HalfNormal("attack_pool_sd", sigma=_ATTACK_POOL_SD_PRIOR)
        defence_pool_sd = pm.HalfNormal("defence_pool_sd", sigma=_DEFENCE_POOL_SD_PRIOR)
        attack_raw = pm.Normal("attack_raw", mu=0.0, sigma=1.0, shape=n_teams)
        defence_raw = pm.Normal("defence_raw", mu=0.0, sigma=1.0, shape=n_teams)
        attack = pm.Deterministic("attack", attack_raw * attack_pool_sd)
        defence = pm.Deterministic("defence", defence_raw * defence_pool_sd)
        home_advantage = pm.Normal(
            "home_advantage", mu=_HOME_ADVANTAGE_PRIOR_MEAN, sigma=_HOME_ADVANTAGE_PRIOR_SD
        )

        lambda_home = pm.math.exp(attack[home_idx] + defence[away_idx] + home_advantage)
        lambda_away = pm.math.exp(attack[away_idx] + defence[home_idx])

        pm.Poisson("home_goals_observed", mu=lambda_home, observed=home_goals)
        pm.Poisson("away_goals_observed", mu=lambda_away, observed=away_goals)

        idata = pm.sample(
            draws=draws,
            tune=tune,
            chains=chains,
            cores=cores,
            random_seed=random_seed,
            progressbar=False,
        )

    total_draws = draws * chains
    divergences = int(idata.sample_stats["diverging"].sum())
    if divergences / total_draws > max_divergent_fraction:
        raise DomainError(
            "Bayesian hierarchical Poisson fit did not converge cleanly: "
            f"{divergences}/{total_draws} draws diverged "
            f"(max allowed fraction {max_divergent_fraction})"
        )

    posterior = idata.posterior
    attack_samples: NDArray[np.float64] = posterior["attack"].to_numpy().reshape(-1, n_teams)
    defence_samples: NDArray[np.float64] = posterior["defence"].to_numpy().reshape(-1, n_teams)
    home_advantage_samples: NDArray[np.float64] = posterior["home_advantage"].to_numpy().reshape(-1)

    return BayesianHierarchicalPoissonPosterior(
        team_ids=tuple(team_ids),
        attack_samples=attack_samples,
        defence_samples=defence_samples,
        home_advantage_samples=home_advantage_samples,
        attack_pool_sd=float(posterior["attack_pool_sd"].to_numpy().mean()),
        defence_pool_sd=float(posterior["defence_pool_sd"].to_numpy().mean()),
    )

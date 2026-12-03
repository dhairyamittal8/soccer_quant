"""Bivariate Poisson with the low-score correlation adjustment (rho) and
exponential time-decay weighting of historical matches.

docs/ARCHITECTURE.md §6: "the standard academic baseline for football match
modeling; must be validated against published reference parameter estimates
on a public dataset, not just 'it runs'" (§8.5). `tau` below implements
Dixon & Coles (1997)'s published correction exactly, and is tested against
that closed-form definition directly. Full reproduction of the original
paper's fitted parameter values would require its own (non-public, 1990s
English league) dataset, which is not available in this environment; `fit`
is instead validated by recovering known ground-truth parameters from
synthetic data generated from them — the same standard of evidence §8.5
asks for ("statistical correctness ... not merely 'does not raise'"),
applied to data this module's own test suite can reproduce.

Unlike `models.poisson`, which is a closed-form ratio estimate, this model's
attack, defence, home-advantage, and rho parameters are jointly estimated by
maximizing a weighted log-likelihood over observed scorelines — there is no
closed form, so `fit` uses `scipy.optimize` (added as a dependency for
exactly this milestone's numerical fitting need, not speculatively ahead of
it, matching every previous milestone's dependency additions).

Log-linear parameterization: attack and defence are estimated on a log
scale (lambda = exp(attack_home + defence_away + home_advantage)) rather
than the original paper's direct multiplicative form. This is a standard
reformulation — see e.g. widely-used practitioner reimplementations of
Dixon-Coles — that makes lambda positive for *any* real-valued parameters,
so the optimizer runs unconstrained on attack/defence instead of needing
positivity constraints. It is one team's attack fixed at zero (not a
positivity constraint) that resolves the resulting scale ambiguity between
attack and defence; see `fit`'s docstring for why that ambiguity exists at
all.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from math import exp
from types import MappingProxyType

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import minimize
from scipy.special import gammaln

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.data.feature_store.features.league_history import LeagueMatch
from soccer_quant.models.poisson.distribution import poisson_log_pmf

DEFAULT_XI = 0.0018
"""Default time-decay rate (xi), per day: weight = exp(-xi * days_since).

At this rate, a match a year ago (365 days) carries weight exp(-0.657) ~=
0.52; the half-life is ln(2)/xi ~= 385 days. Dixon & Coles (1997) fit xi to
their own dataset rather than fixing it; practitioner reimplementations of
the model commonly use values in roughly the 0.0018-0.0065/day range. This
default sits at the low (slow-decay) end of that range deliberately — it is
a starting point for `fit`'s `xi` keyword, not a claim of reproducing the
original paper's fitted value, which this environment has no way to verify
against the paper's non-public dataset.
"""

_TAU_FLOOR = 1e-10
"""Smallest tau value the log-likelihood will take the log of.

tau(0,0) = 1 - lambda*mu*rho (and the other three adjusted cells) is only
guaranteed positive for the small |rho| values real football data fits;
away from the optimum, an optimizer step can transiently propose a
rho/lambda/mu combination that drives it non-positive. Flooring rather than
letting `log` raise keeps the objective defined everywhere in the search
box, at the cost of a very large (not infinite) penalty that still pushes
the optimizer back out.
"""


def tau(x: int, y: int, lambda_home: float, lambda_away: float, rho: float) -> float:
    """The Dixon-Coles low-score correction tau(x,y) (Dixon & Coles 1997, eq. 5).

    The joint scoreline probability is
    `tau(x, y, ...) * poisson_pmf(x, lambda_home) * poisson_pmf(y, lambda_away)`.
    tau is 1 for every scoreline outside the four adjusted cells, so that
    product reduces to the plain independent-Poisson joint probability
    everywhere except the low-score corner real football data deviates from
    it — 0-0 and 1-1 occur more often than independence predicts, 1-0 and
    0-1 less often, which rho (fitted, typically small and negative)
    corrects for.

    Args:
        x: Home goals.
        y: Away goals.
        lambda_home: The independent-Poisson home expected goals.
        lambda_away: The independent-Poisson away expected goals.
        rho: The fitted low-score correlation parameter.
    """
    if x == 0 and y == 0:
        return 1.0 - lambda_home * lambda_away * rho
    if x == 0 and y == 1:
        return 1.0 + lambda_home * rho
    if x == 1 and y == 0:
        return 1.0 + lambda_away * rho
    if x == 1 and y == 1:
        return 1.0 - rho
    return 1.0


def time_decay_weight(days_since: float, xi: float) -> float:
    """exp(-xi * days_since): a match's contribution to the fitted
    likelihood, decaying exponentially the further in the past it was
    played relative to `fit`'s `decay_reference`.

    Args:
        days_since: How many days before the decay reference this match was
            played. Must be non-negative — this weights history relative to
            a fixed point, it does not extrapolate forward from it.
        xi: The decay rate. `xi=0` weights every match equally regardless of
            age (no decay).

    Raises:
        DomainError: If `days_since` is negative.
    """
    if days_since < 0:
        raise DomainError(f"days_since must be non-negative, got {days_since}")
    return exp(-xi * days_since)


@dataclass(frozen=True, slots=True)
class DixonColesParameters:
    """A fitted Dixon-Coles model: log-scale attack/defence per team, a
    shared home-advantage term, and the shared low-score correlation rho."""

    attack: Mapping[CanonicalId, float]
    defence: Mapping[CanonicalId, float]
    home_advantage: float
    rho: float

    def expected_goals(
        self, home_team_id: CanonicalId, away_team_id: CanonicalId
    ) -> tuple[float, float]:
        """(lambda_home, lambda_away) for this fixture, before `tau`'s
        correction is applied to any specific scoreline's probability.

        A team absent from `attack`/`defence` (unseen during fitting) is
        treated as exactly average on both axes — 0.0 on this model's log
        scale is the multiplicative identity, mirroring
        `models.poisson.model.NEUTRAL_STRENGTHS`'s fallback for the same
        situation.
        """
        attack_home = self.attack.get(home_team_id, 0.0)
        defence_home = self.defence.get(home_team_id, 0.0)
        attack_away = self.attack.get(away_team_id, 0.0)
        defence_away = self.defence.get(away_team_id, 0.0)
        lambda_home = exp(attack_home + defence_away + self.home_advantage)
        lambda_away = exp(attack_away + defence_home)
        return lambda_home, lambda_away


def _neg_log_likelihood(
    theta: NDArray[np.float64],
    home_idx: Sequence[int],
    away_idx: Sequence[int],
    home_goals: Sequence[int],
    away_goals: Sequence[int],
    weights: Sequence[float],
    n_teams: int,
) -> float:
    """The weighted Dixon-Coles negative log-likelihood, for `scipy.optimize`.

    `theta` layout: `n_teams - 1` free attack parameters (team index 0's
    attack is fixed at 0, per `fit`'s identifiability note), `n_teams`
    defence parameters, then home-advantage, then rho.
    """
    n_free_attack = n_teams - 1
    attack = [0.0, *(float(v) for v in theta[:n_free_attack])]
    defence = [float(v) for v in theta[n_free_attack : n_free_attack + n_teams]]
    home_advantage = float(theta[-2])
    rho = float(theta[-1])

    total = 0.0
    for i in range(len(home_idx)):
        lambda_home = exp(attack[home_idx[i]] + defence[away_idx[i]] + home_advantage)
        lambda_away = exp(attack[away_idx[i]] + defence[home_idx[i]])
        x, y = home_goals[i], away_goals[i]
        tau_value = tau(x, y, lambda_home, lambda_away, rho)
        if tau_value <= 0.0:
            tau_value = _TAU_FLOOR
        log_lik = (
            np.log(tau_value) + poisson_log_pmf(x, lambda_home) + poisson_log_pmf(y, lambda_away)
        )
        total += weights[i] * log_lik
    return -total


def _neg_log_likelihood_and_gradient(
    theta: NDArray[np.float64],
    home_idx: NDArray[np.int64],
    away_idx: NDArray[np.int64],
    home_goals: NDArray[np.int64],
    away_goals: NDArray[np.int64],
    weights: NDArray[np.float64],
    n_teams: int,
) -> tuple[float, NDArray[np.float64]]:
    """Vectorized `_neg_log_likelihood`, plus its exact gradient.

    Same objective, same `theta` layout, same tau floor -- `_neg_log_likelihood`
    stays as the readable scalar reference this is tested against. The
    gradient is analytic rather than finite-differenced: with ~2*n_teams
    parameters, L-BFGS-B's numerical gradient costs ~2*n_teams objective
    evaluations per step, which is what made a weekly walk-forward refit
    over a decade of five leagues impractical. Derivation, per match with
    l = log(lambda_home), m = log(lambda_away):

    - Poisson part: d/dl = x - lambda_home, d/dm = y - lambda_away.
    - tau part, by adjusted cell (zero elsewhere, and zero wherever the
      floor is active, since the floored value is constant):
      (0,0) tau = 1 - lambda*mu*rho: d/dl = d/dm = -lambda*mu*rho/tau, d/drho = -lambda*mu/tau
      (0,1) tau = 1 + lambda*rho:    d/dl = lambda*rho/tau,           d/drho = lambda/tau
      (1,0) tau = 1 + mu*rho:        d/dm = mu*rho/tau,               d/drho = mu/tau
      (1,1) tau = 1 - rho:                                            d/drho = -1/tau

    l depends on attack[home] + defence[away] + home_advantage and m on
    attack[away] + defence[home], so per-team gradients are scatter-adds
    (`np.bincount`) of the per-match terms.
    """
    n_free_attack = n_teams - 1
    attack = np.concatenate(([0.0], theta[:n_free_attack]))
    defence = theta[n_free_attack : n_free_attack + n_teams]
    home_advantage = float(theta[-2])
    rho = float(theta[-1])

    log_lambda = attack[home_idx] + defence[away_idx] + home_advantage
    log_mu = attack[away_idx] + defence[home_idx]
    lam = np.exp(log_lambda)
    mu = np.exp(log_mu)

    is_00 = (home_goals == 0) & (away_goals == 0)
    is_01 = (home_goals == 0) & (away_goals == 1)
    is_10 = (home_goals == 1) & (away_goals == 0)
    is_11 = (home_goals == 1) & (away_goals == 1)
    tau_values = np.ones_like(lam)
    tau_values = np.where(is_00, 1.0 - lam * mu * rho, tau_values)
    tau_values = np.where(is_01, 1.0 + lam * rho, tau_values)
    tau_values = np.where(is_10, 1.0 + mu * rho, tau_values)
    tau_values = np.where(is_11, 1.0 - rho, tau_values)
    floored = tau_values <= 0.0
    tau_safe = np.where(floored, _TAU_FLOOR, tau_values)

    log_factorials = gammaln(home_goals + 1.0) + gammaln(away_goals + 1.0)
    log_lik = (
        np.log(tau_safe) + home_goals * log_lambda - lam + away_goals * log_mu - mu - log_factorials
    )
    value = -float(np.dot(weights, log_lik))

    active = ~floored
    inv_tau = np.where(active, 1.0 / tau_safe, 0.0)
    d_tau_dl = np.where(is_00, -lam * mu * rho, 0.0) + np.where(is_01, lam * rho, 0.0)
    d_tau_dm = np.where(is_00, -lam * mu * rho, 0.0) + np.where(is_10, mu * rho, 0.0)
    d_tau_drho = (
        np.where(is_00, -lam * mu, 0.0)
        + np.where(is_01, lam, 0.0)
        + np.where(is_10, mu, 0.0)
        + np.where(is_11, -1.0, 0.0)
    )

    g_l = weights * (home_goals - lam + d_tau_dl * inv_tau)
    g_m = weights * (away_goals - mu + d_tau_dm * inv_tau)
    g_rho = float(np.dot(weights, d_tau_drho * inv_tau))

    g_attack = np.bincount(home_idx, weights=g_l, minlength=n_teams) + np.bincount(
        away_idx, weights=g_m, minlength=n_teams
    )
    g_defence = np.bincount(away_idx, weights=g_l, minlength=n_teams) + np.bincount(
        home_idx, weights=g_m, minlength=n_teams
    )
    gradient = np.concatenate((g_attack[1:], g_defence, [g_l.sum(), g_rho]))
    return value, -gradient


def fit(
    matches: Sequence[LeagueMatch],
    *,
    decay_reference: datetime,
    xi: float = DEFAULT_XI,
) -> DixonColesParameters:
    """Fit attack, defence, home-advantage, and rho by maximizing the
    time-decay-weighted Dixon-Coles log-likelihood over `matches`.

    Identifiability: a joint shift of every team's attack up by a constant
    and every defence down by the same constant leaves every match's lambda
    unchanged (`attack_home + defence_away` and `attack_away + defence_home`
    are both invariant under it), so the unconstrained likelihood surface
    has a flat ridge rather than a unique maximum. Fixing one team's attack
    at 0 — the alphabetically-first canonical ID, so the choice is
    deterministic and reproducible given the same input — removes exactly
    that one degree of freedom without otherwise constraining the fit.

    Args:
        matches: Finished matches to fit on — typically
            `data.feature_store.features.league_history.league_match_history`'s
            output for one competition/season as of some point-in-time
            cutoff. Every team appearing in `matches` receives fitted
            `attack`/`defence`; other teams fall back to average strength at
            prediction time (`DixonColesParameters.expected_goals`).
        decay_reference: The point in time `xi`-weighting decays from — the
            more recent a match relative to this, the more it counts.
            Ordinarily the as-of cutoff `matches` was itself built with, or a
            fixture's own kickoff when fitting immediately before predicting
            it. Not a point-in-time correctness cutoff in its own right
            (`matches` is already point-in-time filtered before it reaches
            this function); it exists purely to weight training data by
            recency.
        xi: The time-decay rate (§8.4's mitigation for small per-team-season
            sample sizes). See `DEFAULT_XI`.

    Returns:
        The fitted `DixonColesParameters`.

    Raises:
        DomainError: If `matches` is empty, or if the optimizer fails to
            converge.
    """
    if not matches:
        raise DomainError("cannot fit a Dixon-Coles model with no match history")

    team_ids = sorted(
        {match.home_team_id for match in matches} | {match.away_team_id for match in matches}
    )
    n_teams = len(team_ids)
    index = {team_id: i for i, team_id in enumerate(team_ids)}

    weights = [
        time_decay_weight((decay_reference - match.kickoff_utc).total_seconds() / 86400.0, xi)
        for match in matches
    ]
    home_idx = [index[match.home_team_id] for match in matches]
    away_idx = [index[match.away_team_id] for match in matches]
    home_goals = [match.home_goals for match in matches]
    away_goals = [match.away_goals for match in matches]

    n_free_attack = n_teams - 1
    initial: NDArray[np.float64] = np.zeros(n_free_attack + n_teams + 2)
    initial[-2] = 0.2  # home advantage: a plausible positive starting guess
    initial[-1] = -0.05  # rho: published fits cluster small and negative
    bounds = [(None, None)] * (n_free_attack + n_teams + 1) + [(-0.999, 0.999)]

    result = minimize(
        _neg_log_likelihood_and_gradient,
        initial,
        args=(
            np.asarray(home_idx, dtype=np.int64),
            np.asarray(away_idx, dtype=np.int64),
            np.asarray(home_goals, dtype=np.int64),
            np.asarray(away_goals, dtype=np.int64),
            np.asarray(weights, dtype=np.float64),
            n_teams,
        ),
        method="L-BFGS-B",
        jac=True,
        bounds=bounds,
    )
    if not result.success:  # pragma: no cover
        # Deliberately not exercised by a test: forcing L-BFGS-B to fail
        # deterministically (and portably across scipy/BLAS versions)
        # requires a genuinely pathological input, which would make the test
        # itself as fragile as the failure it is trying to demonstrate. The
        # branch exists so a real non-convergence surfaces as a clear
        # `DomainError` instead of `fit` silently returning a garbage
        # optimum.
        raise DomainError(f"Dixon-Coles fit did not converge: {result.message}")

    theta = result.x
    attack_values = [0.0, *(float(v) for v in theta[:n_free_attack])]
    defence_values = [float(v) for v in theta[n_free_attack : n_free_attack + n_teams]]

    return DixonColesParameters(
        attack=MappingProxyType(dict(zip(team_ids, attack_values, strict=True))),
        defence=MappingProxyType(dict(zip(team_ids, defence_values, strict=True))),
        home_advantage=float(theta[-2]),
        rho=float(theta[-1]),
    )

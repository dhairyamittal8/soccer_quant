"""A lightweight ordinal-logistic Match Winner probability model over Elo
rating difference — a second comparison baseline for M6 Commit 4's
evaluation, alongside the bookmaker's own implied probabilities.

This is *not* docs/ARCHITECTURE.md §6's "Elo — dynamic team strength with
home-advantage and margin-of-victory adjustment" model, which tracks and
updates ratings itself and remains unimplemented in `models/elo/` pending
its own milestone. It only converts the `elo_diff` feature
`data/feature_store/features/elo.py` already computes (from `ClubEloProvider`
ratings) into a calibrated probability, via ordinal logistic regression —
the standard "proportional odds" model for a single ordered categorical
outcome (McCullagh 1980) — fit on the same evaluation window as the Poisson
and Dixon-Coles models it is compared against. Building a full second rating
system would be M6 quietly implementing a later milestone's deliverable
(docs/ROADMAP.md's general rule 2); this is the minimum needed to give the
evaluation a second baseline beyond the bookmaker.

Match Winner is a three-category *ordered* outcome (away < draw < home, on
the "how decisively did the home side win" scale `models.metrics
.ranked_probability_score` also uses), so two cutpoints on a single
rating-difference axis is the right-shaped model — unlike an unordered
multinomial logit, which would spend parameters modelling relationships the
ordering already rules out.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from math import exp, log

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import minimize

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities

_OUTCOME_INDEX = {
    MatchWinnerSelection.AWAY: 0,
    MatchWinnerSelection.DRAW: 1,
    MatchWinnerSelection.HOME: 2,
}

_LOG_FLOOR = 1e-12
"""Smallest probability the fitting log-likelihood will take the log of,
guarding against a transient zero-probability category during optimization,
the same role `dixon_coles.model._TAU_FLOOR` plays there."""


def _sigmoid(x: float) -> float:
    """The logistic sigmoid, computed so it never overflows.

    `1 / (1 + exp(-x))` overflows `exp` for a sufficiently negative `x` (the
    optimizer visits values this extreme while exploring a quasi-separable
    evaluation window, where the likelihood keeps improving far from the
    origin before `fit` settles closer to it). The algebraically equivalent
    `exp(x) / (1 + exp(x))` is safe for `x <= 0` instead, since `exp(x)` is
    then at most 1 — so the branch is chosen to always exponentiate a
    non-positive number.
    """
    if x >= 0:
        return 1.0 / (1.0 + exp(-x))
    z = exp(x)
    return z / (1.0 + z)


def _category_probabilities(
    beta: float, threshold_away_draw: float, threshold_draw_home: float, elo_diff: float
) -> tuple[float, float, float]:
    """(P(away), P(draw), P(home)) from the fitted ordinal logit.

    `threshold_away_draw < threshold_draw_home` is required for these to be
    a valid probability triple (draw's mass is the gap between the two
    cumulative logits); `fit`'s reparameterization guarantees it, and
    `EloBaselineParameters` is only ever constructed by `fit`.
    """
    z = beta * elo_diff
    p_away = _sigmoid(threshold_away_draw - z)
    cumulative_away_or_draw = _sigmoid(threshold_draw_home - z)
    p_draw = cumulative_away_or_draw - p_away
    p_home = 1.0 - cumulative_away_or_draw
    return p_away, p_draw, p_home


@dataclass(frozen=True, slots=True)
class EloBaselineParameters:
    """A fitted ordinal-logit Elo baseline."""

    beta: float
    """Log-odds shift per unit of Elo rating difference."""
    threshold_away_draw: float
    threshold_draw_home: float

    def predict(self, elo_diff: float) -> MatchWinnerProbabilities:
        """Match Winner probabilities for a fixture with this `elo_diff`
        (home rating minus away rating)."""
        p_away, p_draw, p_home = _category_probabilities(
            self.beta, self.threshold_away_draw, self.threshold_draw_home, elo_diff
        )
        return MatchWinnerProbabilities(home=p_home, draw=p_draw, away=p_away)


def _neg_log_likelihood(
    theta: NDArray[np.float64],
    elo_diffs: Sequence[float],
    outcome_indices: Sequence[int],
) -> float:
    """`theta = (beta, threshold_away_draw, gap)`, with
    `threshold_draw_home = threshold_away_draw + exp(gap)` — the
    reparameterization that keeps the two thresholds correctly ordered
    without a constrained optimizer."""
    beta = float(theta[0])
    threshold_away_draw = float(theta[1])
    threshold_draw_home = threshold_away_draw + exp(float(theta[2]))

    total = 0.0
    for elo_diff, outcome_index in zip(elo_diffs, outcome_indices, strict=True):
        probabilities = _category_probabilities(
            beta, threshold_away_draw, threshold_draw_home, elo_diff
        )
        total += log(max(probabilities[outcome_index], _LOG_FLOOR))
    return -total


def fit(observations: Sequence[tuple[float, MatchWinnerSelection]]) -> EloBaselineParameters:
    """Fit `beta` and the two ordinal cutpoints by maximum likelihood.

    Args:
        observations: `(elo_diff, actual_selection)` pairs — one per
            fixture in the evaluation window, `elo_diff` typically from
            `data.feature_store.features.elo.compute`'s `elo_diff` value
            and `actual_selection` the fixture's actual Match Winner result.

    Returns:
        The fitted `EloBaselineParameters`.

    Raises:
        DomainError: If `observations` is empty, or the optimizer fails to
            converge.
    """
    if not observations:
        raise DomainError("cannot fit an Elo baseline with no observations")

    elo_diffs = [elo_diff for elo_diff, _ in observations]
    outcome_indices = [_OUTCOME_INDEX[selection] for _, selection in observations]

    initial: NDArray[np.float64] = np.array([0.001, -0.2, 0.1])
    result = minimize(
        _neg_log_likelihood,
        initial,
        args=(elo_diffs, outcome_indices),
        method="Nelder-Mead",
        # A small or quasi-separable evaluation window (a run of lopsided
        # results) pushes the likelihood surface's optimum a long way from
        # the origin; the default iteration budget is not always enough to
        # reach it even though it exists and Nelder-Mead is converging
        # toward it.
        options={"maxiter": 20000, "maxfev": 20000},
    )
    if not result.success:  # pragma: no cover
        # See dixon_coles.model.fit's identical guard: forcing this
        # deterministically would require a pathological input as fragile
        # as the failure itself.
        raise DomainError(f"Elo baseline fit did not converge: {result.message}")

    beta, threshold_away_draw, gap = (float(v) for v in result.x)
    return EloBaselineParameters(
        beta=beta,
        threshold_away_draw=threshold_away_draw,
        threshold_draw_home=threshold_away_draw + exp(gap),
    )

"""Calibrated stacking of the Elo baseline, Dixon-Coles, the Bayesian
hierarchical Poisson model, and LightGBM's Match Winner probabilities into
one combined probability triple.

docs/ROADMAP.md M10: "Calibrated stacking/blending of Elo, Dixon-Coles,
Bayesian, and LightGBM outputs. This becomes the model pricing consumes."
`ARCHITECTURE.md` §6 names the mechanism: "combines the above via
calibrated stacking/blending (isotonic regression or Platt scaling on
held-out data)."

**Stacking, not blending; Platt scaling, not isotonic regression.** Both
pairs are named as alternatives in the roadmap text; this module picks the
first of each. Isotonic regression is inherently a one-dimensional
monotonic function — it cannot take four sources' probabilities as input
directly, so pairing it with "blending" (average the four into one scalar
first, then calibrate that) is the only way to use it here. Platt scaling
generalizes directly to multiple inputs: fit a logistic function of the
sources' own probabilities, which is exactly stacking's meta-learner shape
— a linear combination of base-model outputs, one per source, through a
softmax rather than a single sigmoid because Match Winner has three
categories rather than two.

**Diagonal, not dense, stacking.** Each output category's logit is a
linear combination of only the four sources' own probability *for that
same category* — the ensemble's fitted probability of a HOME win depends
on what each source thought P(HOME) was, not on what any source thought
P(DRAW) or P(AWAY) was. A dense stacking model (every source's every
category feeding every output logit) would be the more general form, but
it roughly triples the free parameters (12 inputs times 2 free output
logits, plus intercepts, versus this module's 4 inputs times 2) for a
combination the four sources' own probabilities already encode: each
source already computed its own opinion of "how much of the remaining
probability mass goes to draw versus away" internally, so the ensemble
does not need to relearn that relationship from a fifth source's away
column. The diagonal form is also the literal generalization of Platt
scaling the roadmap names — a 1980s calibration technique for one score
into one probability, extended here to *n* scores of the same category
into one probability, not reinvented as a general multinomial classifier
over all 4x3 raw inputs.

**Identifiability, and why AWAY is the reference category.** A softmax
over three categories has one redundant degree of freedom — adding a
constant to every category's logit leaves every predicted probability
unchanged, so an unconstrained fit over all three categories' weights has
a flat ridge rather than a unique optimum, the same shape of
non-identifiability `dixon_coles.model.fit`'s docstring describes for
attack/defence. That module resolves it by fixing one team's attack at
zero; `bayesian.model` resolves the analogous ambiguity through a
zero-mean prior. This module resolves it the same way `dixon_coles` does:
one category — AWAY, the last of `core.markets.MatchWinnerSelection`'s
three values and the reference `models.gbm.model._CLASS_ORDER` already
uses — has its weights and intercept fixed at exactly `0.0`, not fitted.
`EnsembleParameters.weights`/`.intercepts` still carry AWAY's entries
explicitly (as `0.0`) rather than omitting them, so a reader sees the
identifiability constraint in the data rather than needing to know a
convention exists.

Fit via `scipy.optimize.minimize` (L-BFGS-B with the exact gradient of a
vectorized objective). The L2-penalized multinomial logit is convex, so
this reaches the same optimum the original Nelder-Mead fit approximated --
`_neg_log_likelihood` is kept as the readable scalar reference the
vectorized version is tested against -- at a cost that stays practical on
the tens of thousands of fixtures a multi-season walk-forward refit uses.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import exp, log

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import minimize

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities

_LOG_FLOOR = 1e-12
"""Smallest probability the fitting log-likelihood will take the log of,
guarding a transient near-zero category during optimization -- the same
role `elo_baseline._LOG_FLOOR`/`dixon_coles.model._TAU_FLOOR` play there.
"""

_L2_PENALTY = 0.01
"""Ridge penalty on the eight source weights (not the two intercepts),
added to the negative log-likelihood as `_L2_PENALTY * sum(w**2)`.

Not a stabilizer against a numerical edge case -- against a real, common
outcome of stacking a genuinely strong source: if one source's
probabilities are perfectly (or near-perfectly) separated by outcome in
the held-out window, the unregularized maximum-likelihood weight for that
source has no finite optimum at all, since the likelihood strictly
increases as its weight grows without bound. `Nelder-Mead` does not fail
in that case, it diverges: it keeps finding a "better" (higher-likelihood,
more extreme) point every iteration until it exhausts `maxiter`, landing
on an arbitrarily large weight rather than a value that generalizes. This
is the same failure mode Platt's original 1999 paper's own calibration
fit is regularized against, for the same reason -- a small ridge penalty
on the weights is standard practice for logistic-style fits on
calibration data, not an addition beyond what "Platt scaling" means.
"""


def _softmax3(z_home: float, z_draw: float, z_away: float) -> tuple[float, float, float]:
    """`(P(home), P(draw), P(away))` from three logits, stabilized against
    overflow by subtracting the maximum before exponentiating -- the
    standard softmax trick, needed here because a poorly-fit or
    adversarial `by_source` input could otherwise push a logit large
    enough for `exp` to overflow.
    """
    m = max(z_home, z_draw, z_away)
    exp_home = exp(z_home - m)
    exp_draw = exp(z_draw - m)
    exp_away = exp(z_away - m)
    total = exp_home + exp_draw + exp_away
    return exp_home / total, exp_draw / total, exp_away / total


@dataclass(frozen=True, slots=True)
class EnsembleObservation:
    """One fixture's four base-model probability triples, plus the actual
    Match Winner outcome -- what `fit` needs one of per row in its
    held-out training window.

    `by_source` is keyed by whatever name the caller uses for each source
    (e.g. `"elo_baseline_v1"`, `"lightgbm_v1"`) -- this module does not
    hardcode which four models feed it, mirroring `models.evaluation
    .evaluate_match_winner_source`'s own source-agnostic `name: str`.
    Every observation must supply the same set of source names; `fit`
    rejects a window where they differ, since a source silently present in
    some rows and absent in others would make "the ensemble" mean a
    different combination of models from row to row.
    """

    by_source: Mapping[str, MatchWinnerProbabilities]
    actual: MatchWinnerSelection


@dataclass(frozen=True, slots=True)
class EnsembleParameters:
    """A fitted stacking ensemble: one logistic weight per source per
    non-reference category, plus the two category intercepts.

    `source_names` fixes both the set of sources `predict` requires and
    the (arbitrary but fixed, sorted for determinism) order `fit` assigned
    them internally; a caller need not know or preserve that order, since
    both `fit` and `predict` key everything by name.
    """

    source_names: tuple[str, ...]
    weights: Mapping[str, tuple[float, float, float]]
    """Per source, `(w_home, w_draw, w_away)` -- `w_away` is always `0.0`,
    the fixed reference category (see module docstring)."""
    intercepts: tuple[float, float, float]
    """`(b_home, b_draw, b_away)` -- `b_away` is always `0.0`."""

    def predict(
        self, by_source: Mapping[str, MatchWinnerProbabilities]
    ) -> MatchWinnerProbabilities:
        """The ensemble's combined Match Winner probabilities for one
        fixture, from each source's own probabilities for it.

        Args:
            by_source: Must contain every name in `self.source_names`.
                Extra keys beyond those are ignored, so a caller carrying
                a fifth diagnostic-only source in the same mapping (e.g.
                the bookmaker's own implied probabilities, evaluated
                alongside the ensemble per M6-M9's own precedent, but not
                one of its four inputs) does not need to filter it out
                first.

        Raises:
            DomainError: If `by_source` is missing any of
                `self.source_names`. Unlike `LightGBMMatchWinnerModel
                .predict`'s missing-feature-becomes-NaN fallback, a
                missing *source* here is not a normal "nothing computable"
                outcome -- every one of the four models this ensemble
                combines always produces some probability triple (each
                falls back to a neutral/average estimate for data it has
                never seen, rather than returning nothing), so an absent
                source at this point is a caller wiring bug, not a
                legitimate gap to degrade gracefully around.
        """
        missing = [name for name in self.source_names if name not in by_source]
        if missing:
            raise DomainError(
                f"by_source is missing required source(s) {missing}; predict needs all of "
                f"{self.source_names}"
            )

        z_home = self.intercepts[0]
        z_draw = self.intercepts[1]
        for name in self.source_names:
            w_home, w_draw, _ = self.weights[name]
            source_probabilities = by_source[name]
            z_home += w_home * source_probabilities.home
            z_draw += w_draw * source_probabilities.draw

        home, draw, away = _softmax3(z_home, z_draw, 0.0)
        return MatchWinnerProbabilities(home=home, draw=draw, away=away)


def _neg_log_likelihood(
    theta: NDArray[np.float64],
    observations: Sequence[EnsembleObservation],
    source_names: Sequence[str],
) -> float:
    """The negative log-likelihood `fit` minimizes.

    `theta` layout: `n = len(source_names)` HOME weights, then the HOME
    intercept, then `n` DRAW weights, then the DRAW intercept -- `2n + 2`
    free parameters in total. AWAY's weights and intercept are fixed at
    `0.0` throughout (see module docstring), so they never appear in
    `theta`.
    """
    n = len(source_names)
    w_home = theta[:n]
    b_home = float(theta[n])
    w_draw = theta[n + 1 : 2 * n + 1]
    b_draw = float(theta[2 * n + 1])

    total = 0.0
    for observation in observations:
        z_home = b_home + sum(
            float(w_home[i]) * observation.by_source[name].home
            for i, name in enumerate(source_names)
        )
        z_draw = b_draw + sum(
            float(w_draw[i]) * observation.by_source[name].draw
            for i, name in enumerate(source_names)
        )
        home, draw, away = _softmax3(z_home, z_draw, 0.0)
        probability_by_selection = {
            MatchWinnerSelection.HOME: home,
            MatchWinnerSelection.DRAW: draw,
            MatchWinnerSelection.AWAY: away,
        }
        total += log(max(probability_by_selection[observation.actual], _LOG_FLOOR))

    l2_penalty = _L2_PENALTY * (float(np.sum(w_home**2)) + float(np.sum(w_draw**2)))
    return -total + l2_penalty


def _design_matrices(
    observations: Sequence[EnsembleObservation], source_names: Sequence[str]
) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.int64]]:
    """(home-probability matrix, draw-probability matrix, outcome index) --
    one row per observation, one column per source; outcome 0=HOME,
    1=DRAW, 2=AWAY."""
    home = np.array(
        [[o.by_source[name].home for name in source_names] for o in observations], dtype=float
    )
    draw = np.array(
        [[o.by_source[name].draw for name in source_names] for o in observations], dtype=float
    )
    outcome_index = {
        MatchWinnerSelection.HOME: 0,
        MatchWinnerSelection.DRAW: 1,
        MatchWinnerSelection.AWAY: 2,
    }
    actual = np.array([outcome_index[o.actual] for o in observations], dtype=np.int64)
    return home, draw, actual


def _neg_log_likelihood_and_gradient(
    theta: NDArray[np.float64],
    home: NDArray[np.float64],
    draw: NDArray[np.float64],
    actual: NDArray[np.int64],
) -> tuple[float, NDArray[np.float64]]:
    """Vectorized `_neg_log_likelihood` (same `theta` layout, same L2
    penalty) plus its exact gradient.

    The objective is a multinomial logit with an L2 penalty on the weights
    -- convex -- so a gradient method reaches the same optimum Nelder-Mead
    approximates, in a fraction of the evaluations; that difference is what
    makes refitting the ensemble on tens of thousands of fixtures practical.
    With p = softmax(z_home, z_draw, 0):
    d(-log p_y)/dz_home = p_home - [y = HOME], likewise for draw.
    """
    n = home.shape[1]
    w_home = theta[:n]
    b_home = float(theta[n])
    w_draw = theta[n + 1 : 2 * n + 1]
    b_draw = float(theta[2 * n + 1])

    z = np.column_stack([home @ w_home + b_home, draw @ w_draw + b_draw, np.zeros(len(actual))])
    z_max = z.max(axis=1, keepdims=True)
    exp_z = np.exp(z - z_max)
    probabilities = exp_z / exp_z.sum(axis=1, keepdims=True)
    chosen = probabilities[np.arange(len(actual)), actual]
    value = -float(np.sum(np.log(np.maximum(chosen, _LOG_FLOOR))))
    value += _L2_PENALTY * (float(np.sum(w_home**2)) + float(np.sum(w_draw**2)))

    residual_home = probabilities[:, 0] - (actual == 0)
    residual_draw = probabilities[:, 1] - (actual == 1)
    gradient = np.concatenate(
        [
            home.T @ residual_home + 2.0 * _L2_PENALTY * w_home,
            [residual_home.sum()],
            draw.T @ residual_draw + 2.0 * _L2_PENALTY * w_draw,
            [residual_draw.sum()],
        ]
    )
    return value, gradient


def fit(observations: Sequence[EnsembleObservation]) -> EnsembleParameters:
    """Fit the stacking ensemble's weights and intercepts by maximum
    likelihood over `observations`.

    Args:
        observations: One `EnsembleObservation` per fixture in a held-out
            evaluation window -- held out in the sense that matters here:
            fixtures none of the four base models were themselves fit or
            trained on, so this fit learns genuine combination weights
            rather than re-fitting to data the sources have already
            memorized. Producing that window (fitting the four base
            models on an earlier period, then computing their
            probabilities for a later one) is the caller's job, the same
            division of responsibility `dixon_coles.fit`/`bayesian.fit`
            already have with the point-in-time views that produce their
            own `matches` argument.

    Returns:
        The fitted `EnsembleParameters`.

    Raises:
        DomainError: If `observations` is empty, if the observations do
            not all supply the same set of source names, or if the
            optimizer fails to converge.
    """
    if not observations:
        raise DomainError("cannot fit an ensemble with no observations")

    source_names = tuple(sorted(observations[0].by_source.keys()))
    for observation in observations:
        if tuple(sorted(observation.by_source.keys())) != source_names:
            raise DomainError(
                "every observation must supply probabilities from the same set of sources; "
                f"got {sorted(observation.by_source.keys())} and {source_names}"
            )

    n = len(source_names)
    initial: NDArray[np.float64] = np.zeros(2 * n + 2)
    # A weight of 1.0 per source (rather than 0.0) is a better starting
    # point than the origin: it is the "simple average of the sources"
    # solution up to the softmax normalization, a reasonable prior belief
    # about what stacking four already-reasonable models should look like
    # before the data pulls it toward trusting some more than others.
    initial[:n] = 1.0
    initial[n + 1 : 2 * n + 1] = 1.0

    home, draw, actual = _design_matrices(observations, source_names)
    result = minimize(
        _neg_log_likelihood_and_gradient,
        initial,
        args=(home, draw, actual),
        method="L-BFGS-B",
        jac=True,
        options={"maxiter": 20000},
    )
    if not result.success:  # pragma: no cover
        # See dixon_coles.model.fit's identical guard: forcing this
        # deterministically would require a pathological input as fragile
        # as the failure itself.
        raise DomainError(f"ensemble fit did not converge: {result.message}")

    theta = result.x
    w_home = [float(v) for v in theta[:n]]
    b_home = float(theta[n])
    w_draw = [float(v) for v in theta[n + 1 : 2 * n + 1]]
    b_draw = float(theta[2 * n + 1])

    weights = {name: (w_home[i], w_draw[i], 0.0) for i, name in enumerate(source_names)}
    return EnsembleParameters(
        source_names=source_names,
        weights=weights,
        intercepts=(b_home, b_draw, 0.0),
    )

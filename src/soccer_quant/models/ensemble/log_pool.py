"""Logarithmic opinion pooling: the stacking ensemble that can say "trust the market".

`models.ensemble.model` (M10) stacks sources linearly in *probability* space:
`z_home = b + sum_s w_s * p_s(home)`, then a softmax. That family cannot
reproduce even one of its own inputs: the softmax of a probability triple is
not that triple, so the best it can do with a single excellent source is an
approximation of it. On real data this showed up exactly where it hurts --
draw probabilities, which vary over a narrow range, get flattened toward the
average, and the combined model scored *worse* than the bookmaker it was
given as an input (see reports/RESULTS.md).

Log pooling combines sources in *log-probability* space instead:

    p(k) proportional to exp(b_k + sum_s w_s * log p_s(k))

with one weight per source shared across the three outcomes, and intercepts
for home and draw (away is the reference). Setting one source's weight to 1
and everything else to 0 recovers that source exactly, so the model nests
"just use the market" and can only improve on it by learning genuine
corrections. It is the standard combiner in the forecast-aggregation
literature (Genest & Zidek 1986), and the geometric mean of the sources is
the special case `w_s = 1/S`, `b = 0`.

Weights are not constrained to be positive or to sum to one: a weight above
1 on a sharp source extremizes it, a small negative weight on a weaker,
correlated source subtracts the part of its signal the sharp source already
contains -- both standard, and both visible in the fitted weights the
report prints.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import minimize

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models.ensemble.model import EnsembleObservation
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities

_PROBABILITY_FLOOR = 1e-6
"""Floor before taking logs: a source that puts ~0 on an outcome that then
happens must cost a large but finite penalty, not an infinite one."""

_OUTCOME_INDEX = {
    MatchWinnerSelection.HOME: 0,
    MatchWinnerSelection.DRAW: 1,
    MatchWinnerSelection.AWAY: 2,
}


@dataclass(frozen=True, slots=True)
class LogPoolParameters:
    """A fitted log opinion pool."""

    source_names: tuple[str, ...]
    weights: Mapping[str, float]
    intercepts: tuple[float, float, float]
    """`(b_home, b_draw, b_away)`; `b_away` is always `0.0`."""

    def predict(
        self, by_source: Mapping[str, MatchWinnerProbabilities]
    ) -> MatchWinnerProbabilities:
        missing = [name for name in self.source_names if name not in by_source]
        if missing:
            raise DomainError(f"by_source is missing required source(s) {missing}")
        logs = np.array([_log_triple(by_source[name]) for name in self.source_names])
        weights = np.array([self.weights[name] for name in self.source_names])
        z = weights @ logs + np.asarray(self.intercepts)
        home, draw, away = _softmax(z[None, :])[0]
        return MatchWinnerProbabilities(home=float(home), draw=float(draw), away=float(away))


def _log_triple(p: MatchWinnerProbabilities) -> tuple[float, float, float]:
    return (
        float(np.log(max(p.home, _PROBABILITY_FLOOR))),
        float(np.log(max(p.draw, _PROBABILITY_FLOOR))),
        float(np.log(max(p.away, _PROBABILITY_FLOOR))),
    )


def _softmax(z: NDArray[np.float64]) -> NDArray[np.float64]:
    shifted = np.exp(z - z.max(axis=1, keepdims=True))
    return np.asarray(shifted / shifted.sum(axis=1, keepdims=True))


def _neg_log_likelihood_and_gradient(
    theta: NDArray[np.float64], logs: NDArray[np.float64], actual: NDArray[np.int64]
) -> tuple[float, NDArray[np.float64]]:
    """`theta = (w_1..w_S, b_home, b_draw)`; `logs` has shape (n, S, 3).

    With z_k = sum_s w_s * L_sk + b_k and p = softmax(z):
    d(-log p_y)/dw_s = sum_k p_k L_sk - L_sy, d(-log p_y)/db_k = p_k - [y = k].
    """
    n_sources = logs.shape[1]
    weights = theta[:n_sources]
    intercepts = np.array([theta[n_sources], theta[n_sources + 1], 0.0])
    z = np.einsum("nsk,s->nk", logs, weights) + intercepts
    probabilities = _softmax(z)
    rows = np.arange(len(actual))
    value = -float(np.sum(np.log(probabilities[rows, actual])))

    residual = probabilities.copy()
    residual[rows, actual] -= 1.0
    grad_weights = np.einsum("nsk,nk->s", logs, residual)
    grad_intercepts = residual[:, :2].sum(axis=0)
    return value, np.concatenate([grad_weights, grad_intercepts])


def fit(observations: Sequence[EnsembleObservation]) -> LogPoolParameters:
    """Maximum-likelihood log-pool weights over a held-out window.

    Takes the same `EnsembleObservation`s as `models.ensemble.fit`, so the two
    combiners are drop-in alternatives over the same base-model output.

    Raises:
        DomainError: If `observations` is empty, the sources differ between
            observations, or the optimizer fails.
    """
    if not observations:
        raise DomainError("cannot fit a log pool with no observations")
    source_names = tuple(sorted(observations[0].by_source))
    for observation in observations:
        if tuple(sorted(observation.by_source)) != source_names:
            raise DomainError("every observation must supply the same set of sources")

    logs = np.array(
        [[_log_triple(o.by_source[name]) for name in source_names] for o in observations]
    )
    actual = np.array([_OUTCOME_INDEX[o.actual] for o in observations], dtype=np.int64)
    initial = np.concatenate([np.full(len(source_names), 1.0 / len(source_names)), [0.0, 0.0]])
    result = minimize(
        _neg_log_likelihood_and_gradient,
        initial,
        args=(logs, actual),
        method="L-BFGS-B",
        jac=True,
    )
    if not result.success:  # pragma: no cover - see dixon_coles.fit's identical guard
        raise DomainError(f"log pool fit did not converge: {result.message}")
    theta = result.x
    n = len(source_names)
    return LogPoolParameters(
        source_names=source_names,
        weights={name: float(theta[i]) for i, name in enumerate(source_names)},
        intercepts=(float(theta[n]), float(theta[n + 1]), 0.0),
    )

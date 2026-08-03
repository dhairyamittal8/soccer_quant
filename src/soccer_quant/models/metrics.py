"""The Ranked Probability Score (RPS): the calibration metric
`backtest.engine` does not already provide.

Brier score, log loss, and the calibration curve are already computed by
`backtest.engine.evaluate` (M5) for any per-selection `Prediction` stream —
`models.evaluation` reuses that harness directly rather than duplicating it.
RPS is different: it scores one fixture's *full* ordered outcome
distribution at once, which does not fit `evaluate`'s per-selection shape,
so it is computed separately here and combined with `evaluate`'s output in
`models.evaluation`.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from soccer_quant.core.exceptions import DomainError

_SUM_TOLERANCE = 1e-6


def ranked_probability_score(probabilities: Sequence[float], actual_index: int) -> float:
    """The Ranked Probability Score (Epstein 1969) for one ordered-outcome
    forecast.

    RPS = 1/(r-1) * sum_{i=1}^{r-1} (CumPred_i - CumActual_i)^2

    where `r` is the number of ordered categories, `CumPred_i` is the
    predicted probability mass on the first `i` categories, and
    `CumActual_i` is 1 if the true category is among the first `i` and 0
    otherwise. Unlike a category-by-category Brier score, RPS rewards a
    forecast that misses onto an *adjacent* category less than one that
    misses onto a distant one — the reason it is the standard metric for
    ordered outcomes such as Match Winner (away < draw < home), rather than
    treating the three selections as an unordered multiclass problem.

    A perfect forecast (probability 1 on the true category) scores 0; the
    theoretical maximum is 1 (probability 1 on the category furthest from
    the truth on the ordering).

    Args:
        probabilities: The forecast probability for each ordered category,
            in order. Must sum to 1.
        actual_index: The index (into `probabilities`) of the category that
            actually occurred.

    Raises:
        DomainError: If there are fewer than two categories, `actual_index`
            is out of range, or `probabilities` does not sum to 1.
    """
    r = len(probabilities)
    if r < 2:
        raise DomainError(f"ranked probability score needs at least 2 categories, got {r}")
    if not 0 <= actual_index < r:
        raise DomainError(f"actual_index {actual_index} is out of range for {r} categories")
    total_probability = sum(probabilities)
    if not math.isclose(total_probability, 1.0, abs_tol=_SUM_TOLERANCE):
        raise DomainError(f"probabilities must sum to 1.0, got {total_probability}")

    cumulative_predicted = 0.0
    cumulative_actual = 0.0
    total = 0.0
    for i in range(r - 1):
        cumulative_predicted += probabilities[i]
        cumulative_actual += 1.0 if i == actual_index else 0.0
        total += (cumulative_predicted - cumulative_actual) ** 2
    return total / (r - 1)

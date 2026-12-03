"""Calibrated stacking of the Elo baseline, Dixon-Coles, the Bayesian
hierarchical Poisson model, and LightGBM's Match Winner probabilities.
See `model.py` for the diagonal Platt-scaling-style softmax meta-learner
and `docs/ARCHITECTURE.md` §6 for this model's role as what pricing (M11)
actually consumes. `log_pool.py` is the log-opinion-pool alternative that
nests every source exactly -- the combiner the research study found to
match the bookmaker where the linear stacker could not.
"""

from __future__ import annotations

from soccer_quant.models.ensemble import log_pool
from soccer_quant.models.ensemble.log_pool import LogPoolParameters
from soccer_quant.models.ensemble.model import (
    EnsembleObservation,
    EnsembleParameters,
    fit,
)

__all__ = [
    "EnsembleObservation",
    "EnsembleParameters",
    "LogPoolParameters",
    "fit",
    "log_pool",
]

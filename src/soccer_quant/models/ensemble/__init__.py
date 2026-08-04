"""Calibrated stacking of the Elo baseline, Dixon-Coles, the Bayesian
hierarchical Poisson model, and LightGBM's Match Winner probabilities.
See `model.py` for the diagonal Platt-scaling-style softmax meta-learner
and `docs/ARCHITECTURE.md` §6 for this model's role as what pricing (M11)
actually consumes.
"""

from __future__ import annotations

from soccer_quant.models.ensemble.model import (
    EnsembleObservation,
    EnsembleParameters,
    fit,
)

__all__ = [
    "EnsembleObservation",
    "EnsembleParameters",
    "fit",
]

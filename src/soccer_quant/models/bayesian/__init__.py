"""Bayesian hierarchical Poisson model with partial pooling across teams,
fit via PyMC. See `model.py` for the non-centered hierarchical
parameterization, the MCMC fitting, and `docs/ARCHITECTURE.md` §6 and §8.4
for this model's role addressing the small-sample problem.
"""

from __future__ import annotations

from soccer_quant.models.bayesian.model import BayesianHierarchicalPoissonPosterior, fit

__all__ = [
    "BayesianHierarchicalPoissonPosterior",
    "fit",
]

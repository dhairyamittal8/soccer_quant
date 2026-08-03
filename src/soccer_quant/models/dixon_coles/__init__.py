"""Bivariate Poisson with low-score correlation and time-decay weighting.

See `model.py` for the tau correction, the time-decay weighting, and the MLE
parameter estimation, and `docs/ARCHITECTURE.md` §6 for this model's role as
"the standard academic baseline for football match modeling."
"""

from __future__ import annotations

from soccer_quant.models.dixon_coles.model import (
    DEFAULT_XI,
    DixonColesParameters,
    fit,
    tau,
    time_decay_weight,
)

__all__ = [
    "DEFAULT_XI",
    "DixonColesParameters",
    "fit",
    "tau",
    "time_decay_weight",
]

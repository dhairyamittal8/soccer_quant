"""Independent home/away goal-scoring-rate Poisson model.

See `model.py` for the ratio-based attack/defence strength estimation and
`docs/ARCHITECTURE.md` §6 for this model's role as the sanity-check baseline
for Dixon-Coles.
"""

from __future__ import annotations

from soccer_quant.models.poisson.model import NEUTRAL_STRENGTHS, PoissonModel, TeamStrengths, fit

__all__ = [
    "NEUTRAL_STRENGTHS",
    "PoissonModel",
    "TeamStrengths",
    "fit",
]

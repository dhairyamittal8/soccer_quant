"""Model registry: versioned artifacts and training metadata. See
docs/ARCHITECTURE.md §8.7 and ADR-0011.

`ports.py` defines the interface (Milestone 13 commit 1), `postgres.py` the
concrete backend (commit 2), and `promotion.py` the one path by which a
successful `experiment.ExperimentRun` becomes a citable `model_version`
(commit 4).
"""

from __future__ import annotations

from soccer_quant.registry.ports import ModelRegistry, ModelRegistryEntry
from soccer_quant.registry.promotion import derive_model_version, promote, promote_run_id

__all__ = [
    "ModelRegistry",
    "ModelRegistryEntry",
    "derive_model_version",
    "promote",
    "promote_run_id",
]

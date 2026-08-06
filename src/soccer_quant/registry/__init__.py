"""Model registry: versioned artifacts and training metadata. See
docs/ARCHITECTURE.md §8.7 and ADR-0011.

Interfaces only as of this commit (Milestone 13 commit 1) -- `ModelRegistryEntry`
and `ModelRegistry` in `ports.py`. The concrete Postgres-backed implementation
lands in a following M13 commit, per ADR-0011.
"""

from __future__ import annotations

from soccer_quant.registry.ports import ModelRegistry, ModelRegistryEntry

__all__ = [
    "ModelRegistry",
    "ModelRegistryEntry",
]

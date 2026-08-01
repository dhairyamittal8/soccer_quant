"""Shared, dependency-free domain primitives: exceptions and Protocols.

Everything in this package must remain free of I/O and free of any vendor
or storage-engine dependency. It defines the vocabulary that every other
layer (data, models, pricing, risk) is written against, per
docs/ARCHITECTURE.md §3 — dependencies point inward, and this is the
innermost layer.

Populated starting in Milestone 2 (core domain types and provider
Protocols); left intentionally empty in Milestone 1, which builds only the
surrounding scaffolding.
"""

from __future__ import annotations

__all__: list[str] = []

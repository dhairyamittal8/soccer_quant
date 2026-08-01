"""Canonical pydantic entity definitions (Match, Team, Player, OddsQuote, ...).
Every vendor adapter maps into these; nothing vendor-shaped crosses this
boundary. See docs/ARCHITECTURE.md §5.3.

Intentionally empty in Milestone 1 (scaffolding only, per the project's
incremental-delivery rule in docs/ROADMAP.md) — populated starting in
Milestone 2.
"""

from __future__ import annotations

__all__: list[str] = []

"""Outermost adapters connecting soccer_quant to third-party systems.

Only a child integration package may depend on a third-party engine. Domain
and data packages remain importable without those engines, per
`docs/ARCHITECTURE.md` §3.1 and ADR-0002.
"""

from __future__ import annotations

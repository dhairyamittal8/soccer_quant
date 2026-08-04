"""Implied probability extraction, overround removal, expected value, and
Closing Line Value tracking. See `docs/ARCHITECTURE.md` §7. `overround.py`
(M11 commit 1) has proportional and Shin's method overround removal;
expected value and CLV tracking land in later M11 commits.
"""

from __future__ import annotations

from soccer_quant.pricing.overround import (
    ShinDevig,
    proportional_overround_removal,
    raw_implied_probabilities,
    shin_overround_removal,
)

__all__ = [
    "ShinDevig",
    "proportional_overround_removal",
    "raw_implied_probabilities",
    "shin_overround_removal",
]

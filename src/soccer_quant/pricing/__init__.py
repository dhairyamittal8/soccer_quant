"""Implied probability extraction, overround removal, expected value, and
Closing Line Value tracking. See `docs/ARCHITECTURE.md` §7. `overround.py`
(M11 commit 1) has proportional and Shin's method overround removal;
`expected_value.py` (M11 commit 2) has expected value against a book's
raw prices; `clv.py` (M11 commit 3) tracks Closing Line Value against
`backtest.engine`'s signal-time-evaluated outcomes.
"""

from __future__ import annotations

from soccer_quant.pricing.clv import ClosingLineValue, ClvSummary, track_closing_line_value
from soccer_quant.pricing.expected_value import ExpectedValue, expected_values
from soccer_quant.pricing.overround import (
    ShinDevig,
    proportional_overround_removal,
    raw_implied_probabilities,
    shin_overround_removal,
)

__all__ = [
    "ClosingLineValue",
    "ClvSummary",
    "ExpectedValue",
    "ShinDevig",
    "expected_values",
    "proportional_overround_removal",
    "raw_implied_probabilities",
    "shin_overround_removal",
    "track_closing_line_value",
]

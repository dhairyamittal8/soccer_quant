"""Backtest engine with realistic execution modeling (signal-time odds, not
closing odds) and no-lookahead enforcement. See
`docs/ARCHITECTURE.md` §8.6.
"""

from __future__ import annotations

from soccer_quant.backtest.engine import (
    CalibrationBin,
    EvaluationResult,
    PredictionOutcome,
    evaluate,
)

__all__ = [
    "CalibrationBin",
    "EvaluationResult",
    "PredictionOutcome",
    "evaluate",
]

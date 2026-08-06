"""Experiment tracking integration for training runs. See
docs/ARCHITECTURE.md §8.7 and ADR-0011.

`ports.py` defines the interface (Milestone 13 commit 1) and `postgres.py`
the concrete backend (commit 2). `models.tracking.track_training_run`
(commit 3) is what actually records a run around a real fit/evaluation
call.
"""

from __future__ import annotations

from soccer_quant.experiment.ports import (
    ConfigValue,
    ExperimentRun,
    ExperimentStatus,
    ExperimentTracker,
)

__all__ = [
    "ConfigValue",
    "ExperimentRun",
    "ExperimentStatus",
    "ExperimentTracker",
]

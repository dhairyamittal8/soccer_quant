"""Data freshness monitoring and model performance drift detection
(Milestone 15). See `docs/ROADMAP.md`.

`ports.py` defines the interfaces (commit 1): what a freshness/drift check
reports, and the generic metrics-emission seam `docs/ARCHITECTURE.md` §10
already promised. `freshness.py` (commit 2) and `drift.py` (commit 3) are
the checks themselves, each composing existing modules
(`data.storage.ports.DatasetVersionRepository`, `models.evaluation`,
`experiment.ports.ExperimentTracker`) rather than duplicating them.
"""

from __future__ import annotations

from soccer_quant.monitoring.drift import detect_drift, detect_drift_all, drift_against_baseline
from soccer_quant.monitoring.freshness import check_all, check_freshness
from soccer_quant.monitoring.ports import DriftReport, FreshnessReport, MetricsSink
from soccer_quant.monitoring.sinks import LoggingMetricsSink

__all__ = [
    "DriftReport",
    "FreshnessReport",
    "LoggingMetricsSink",
    "MetricsSink",
    "check_all",
    "check_freshness",
    "detect_drift",
    "detect_drift_all",
    "drift_against_baseline",
]

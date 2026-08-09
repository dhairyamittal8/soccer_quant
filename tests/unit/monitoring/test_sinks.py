"""Tests for soccer_quant.monitoring.sinks.LoggingMetricsSink."""

from __future__ import annotations

import structlog

from soccer_quant.monitoring.sinks import LoggingMetricsSink


class TestLoggingMetricsSink:
    def test_emit_logs_the_metric_name_value_and_tags(self) -> None:
        with structlog.testing.capture_logs() as captured:
            LoggingMetricsSink().emit("risk_of_ruin", 0.05, tags={"model_version": "demo-run-1"})

        (entry,) = captured
        assert entry["event"] == "metric_emitted"
        assert entry["metric"] == "risk_of_ruin"
        assert entry["value"] == 0.05
        assert entry["model_version"] == "demo-run-1"

    def test_emit_accepts_empty_tags(self) -> None:
        with structlog.testing.capture_logs() as captured:
            LoggingMetricsSink().emit("dataset_age_seconds", 3600.0, tags={})

        (entry,) = captured
        assert entry["metric"] == "dataset_age_seconds"

"""Tests for soccer_quant.monitoring.drift.

`detect_drift`/`detect_drift_all` are under test directly as pure
functions; `drift_against_baseline` against a local in-memory
`ExperimentTracker` fake, the same "each test file defines its own fake"
convention `tests/unit/monitoring/test_freshness.py` already follows for
`DatasetVersionRepository`.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from soccer_quant.core.exceptions import DomainError, ExperimentRunError
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.monitoring.drift import detect_drift, detect_drift_all, drift_against_baseline

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


class InMemoryExperimentTracker:
    """Minimal local fake -- only `.require` is exercised by this module,
    matching `tests/unit/pipelines/test_live_loop.py`'s own `StubTracker`
    shape for the same Protocol."""

    def __init__(self, *runs: ExperimentRun) -> None:
        self._runs = {run.run_id: run for run in runs}

    def record(self, run: ExperimentRun) -> None:  # pragma: no cover - unused
        raise NotImplementedError

    def get(self, run_id: str) -> ExperimentRun | None:
        return self._runs.get(run_id)

    def require(self, run_id: str) -> ExperimentRun:
        run = self.get(run_id)
        if run is None:
            raise ExperimentRunError(f"no experiment run recorded as {run_id!r}")
        return run

    def iter_runs(self, *, model_family: str | None = None) -> Iterator[ExperimentRun]:
        yield from self._runs.values()


def _run(run_id: str = "run-1", **metrics: float) -> ExperimentRun:
    return ExperimentRun(
        run_id=run_id,
        model_family="lightgbm_match_winner",
        started_at=BASE - timedelta(days=2),
        finished_at=BASE - timedelta(days=2) + timedelta(minutes=5),
        status=ExperimentStatus.COMPLETED,
        dataset_version_id="gold-1",
        feature_set_version="v1",
        config={},
        random_seed=42,
        metrics=metrics,
    )


class TestDetectDrift:
    def test_builds_a_report_with_the_given_evaluation_instant(self) -> None:
        report = detect_drift("brier_score", 0.26, 0.20, threshold=0.05, evaluated_at=BASE)

        assert report.metric_name == "brier_score"
        assert report.evaluated_at == BASE
        assert report.baseline_value == 0.20
        assert report.current_value == 0.26
        assert report.threshold == 0.05
        assert report.is_drifting is True


class TestDetectDriftAll:
    def test_one_report_per_configured_metric(self) -> None:
        reports = detect_drift_all(
            current={"brier_score": 0.21, "log_loss": 0.62},
            baseline={"brier_score": 0.20, "log_loss": 0.60},
            thresholds={"brier_score": 0.05, "log_loss": 0.05},
            evaluated_at=BASE,
        )

        by_name = {r.metric_name: r for r in reports}
        assert len(reports) == 2
        assert by_name["brier_score"].is_drifting is False
        assert by_name["log_loss"].is_drifting is False

    def test_a_genuine_movement_beyond_threshold_is_reported_not_raised(self) -> None:
        reports = detect_drift_all(
            current={"brier_score": 0.35},
            baseline={"brier_score": 0.20},
            thresholds={"brier_score": 0.05},
            evaluated_at=BASE,
        )

        (report,) = reports
        assert report.is_drifting is True

    def test_every_report_shares_the_given_evaluated_at(self) -> None:
        reports = detect_drift_all(
            current={"brier_score": 0.20, "log_loss": 0.60},
            baseline={"brier_score": 0.20, "log_loss": 0.60},
            thresholds={"brier_score": 0.05, "log_loss": 0.05},
            evaluated_at=BASE,
        )

        assert all(report.evaluated_at == BASE for report in reports)

    def test_empty_thresholds_reports_nothing(self) -> None:
        reports = detect_drift_all(current={}, baseline={}, thresholds={}, evaluated_at=BASE)

        assert reports == ()

    def test_a_metric_missing_from_current_raises(self) -> None:
        with pytest.raises(DomainError, match="current evaluation has no such metric"):
            detect_drift_all(
                current={},
                baseline={"brier_score": 0.20},
                thresholds={"brier_score": 0.05},
                evaluated_at=BASE,
            )

    def test_a_metric_missing_from_baseline_raises(self) -> None:
        with pytest.raises(DomainError, match="baseline has no such metric"):
            detect_drift_all(
                current={"brier_score": 0.22},
                baseline={},
                thresholds={"brier_score": 0.05},
                evaluated_at=BASE,
            )

    def test_an_unconfigured_metric_present_in_both_is_ignored(self) -> None:
        # Only `thresholds` decides what gets checked -- an extra key in
        # `current`/`baseline` that nothing configured is not this
        # function's business.
        reports = detect_drift_all(
            current={"brier_score": 0.20, "mean_ranked_probability_score": 0.15},
            baseline={"brier_score": 0.20, "mean_ranked_probability_score": 0.99},
            thresholds={"brier_score": 0.05},
            evaluated_at=BASE,
        )

        assert len(reports) == 1
        assert reports[0].metric_name == "brier_score"


class TestDriftAgainstBaseline:
    def test_resolves_the_baseline_from_the_tracker(self) -> None:
        tracker = InMemoryExperimentTracker(_run("run-1", brier_score=0.20, log_loss=0.60))

        (report,) = drift_against_baseline(
            "run-1",
            {"brier_score": 0.24},
            tracker=tracker,
            thresholds={"brier_score": 0.05},
            evaluated_at=BASE,
        )

        assert report.baseline_value == 0.20
        assert report.current_value == 0.24
        assert report.is_drifting is False

    def test_an_unknown_run_id_raises_the_trackers_own_error(self) -> None:
        tracker = InMemoryExperimentTracker()

        with pytest.raises(ExperimentRunError):
            drift_against_baseline(
                "no-such-run",
                {"brier_score": 0.24},
                tracker=tracker,
                thresholds={"brier_score": 0.05},
                evaluated_at=BASE,
            )

    def test_a_metric_the_baseline_never_recorded_raises(self) -> None:
        tracker = InMemoryExperimentTracker(_run("run-1", brier_score=0.20))

        with pytest.raises(DomainError, match="baseline has no such metric"):
            drift_against_baseline(
                "run-1",
                {"log_loss": 0.62},
                tracker=tracker,
                thresholds={"log_loss": 0.05},
                evaluated_at=BASE,
            )

"""Tests for soccer_quant.monitoring.ports.

`FreshnessReport`/`DriftReport` have no behaviour beyond their two
computed properties (`is_stale`/`is_drifting` and `delta`) -- what is
under test here is that arithmetic, pinned directly, plus that
`MetricsSink` is satisfied structurally by a plain class (the same
`runtime_checkable` contract `risk.staking.StakingPolicy` and
`risk.gate.RiskRule` already establish elsewhere).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from soccer_quant.monitoring.ports import DriftReport, FreshnessReport, MetricsSink

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


class TestFreshnessReport:
    def test_never_registered_is_stale(self) -> None:
        report = FreshnessReport(
            dataset_name="market_odds",
            latest_version_id=None,
            checked_at=BASE,
            age=None,
            max_age=timedelta(hours=24),
        )
        assert report.is_stale is True

    def test_age_within_max_age_is_not_stale(self) -> None:
        report = FreshnessReport(
            dataset_name="market_odds",
            latest_version_id="v1",
            checked_at=BASE,
            age=timedelta(hours=1),
            max_age=timedelta(hours=24),
        )
        assert report.is_stale is False

    def test_age_beyond_max_age_is_stale(self) -> None:
        report = FreshnessReport(
            dataset_name="market_odds",
            latest_version_id="v1",
            checked_at=BASE,
            age=timedelta(hours=48),
            max_age=timedelta(hours=24),
        )
        assert report.is_stale is True

    def test_age_exactly_at_max_age_is_not_stale(self) -> None:
        # Strictly greater-than, matching `RiskDecision.shrunk`'s own
        # strict-inequality convention for a boundary case.
        report = FreshnessReport(
            dataset_name="market_odds",
            latest_version_id="v1",
            checked_at=BASE,
            age=timedelta(hours=24),
            max_age=timedelta(hours=24),
        )
        assert report.is_stale is False


class TestDriftReport:
    def test_delta_is_current_minus_baseline(self) -> None:
        report = DriftReport(
            metric_name="brier_score",
            evaluated_at=BASE,
            baseline_value=0.20,
            current_value=0.26,
            threshold=0.05,
        )
        assert report.delta == pytest.approx(0.06)

    def test_delta_beyond_threshold_is_drifting(self) -> None:
        report = DriftReport(
            metric_name="brier_score",
            evaluated_at=BASE,
            baseline_value=0.20,
            current_value=0.30,
            threshold=0.05,
        )
        assert report.is_drifting is True

    def test_delta_within_threshold_is_not_drifting(self) -> None:
        report = DriftReport(
            metric_name="brier_score",
            evaluated_at=BASE,
            baseline_value=0.20,
            current_value=0.22,
            threshold=0.05,
        )
        assert report.is_drifting is False

    def test_a_negative_delta_is_compared_by_magnitude(self) -> None:
        # An improved (lower Brier score) metric is still "drift" from the
        # baseline in the statistical sense this report names -- the sign
        # says direction, `is_drifting` cares only about magnitude.
        report = DriftReport(
            metric_name="brier_score",
            evaluated_at=BASE,
            baseline_value=0.20,
            current_value=0.05,
            threshold=0.05,
        )
        assert report.delta < 0
        assert report.is_drifting is True


class TestMetricsSinkProtocol:
    def test_a_plain_class_with_emit_satisfies_the_protocol_structurally(self) -> None:
        class _Sink:
            def emit(self, name: str, value: float, *, tags: dict[str, str]) -> None:
                pass

        assert isinstance(_Sink(), MetricsSink)

    def test_a_class_missing_emit_does_not_satisfy_the_protocol(self) -> None:
        class _NotASink:
            pass

        assert not isinstance(_NotASink(), MetricsSink)

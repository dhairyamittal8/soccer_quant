"""Monitoring interfaces: what a freshness check and a drift check report,
and where an emitted metric goes (Milestone 15 commit 1).

`docs/ARCHITECTURE.md` §8.7's own precedent -- "a lightweight ... backend
is acceptable before reaching for heavier infrastructure" -- and §10's
explicit deferral -- "the interface for emitting metrics is kept generic
so Prometheus or similar can be added later without refactoring call
sites" -- both apply here exactly as they did to M13's registry/tracker
staging. `FreshnessReport`/`DriftReport` are the two things this milestone
actually checks; `MetricsSink` is the seam §10 already promised, given a
shape for the first time. No concrete backend beyond one logging
implementation lands in this commit -- `freshness.py`/`drift.py` (commits
2-3) are the checks that produce these reports.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from soccer_quant.core.types import UtcDatetime


class FreshnessReport(BaseModel):
    """How stale one named dataset is, as of one instant.

    `is_stale` is a computed property, not a stored field -- the same
    "derive, don't duplicate" choice `risk.gate.RiskDecision.vetoed`/
    `.shrunk` already make, so this report can never disagree with its own
    `age`/`max_age`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_name: str = Field(min_length=1)
    latest_version_id: str | None
    """`None` means no snapshot has ever been registered for this dataset
    -- a real, reportable finding (maximally stale), not an error."""

    checked_at: UtcDatetime
    age: timedelta | None
    """Time between the latest snapshot's `created_at` and `checked_at`.
    `None` exactly when `latest_version_id` is `None` -- there is nothing
    to measure the age of."""

    max_age: timedelta = Field(gt=timedelta(0))

    @property
    def is_stale(self) -> bool:
        return self.age is None or self.age > self.max_age


class DriftReport(BaseModel):
    """How far one metric has moved from its training-time baseline, as of
    one evaluation instant -- "drift *over time*" (`docs/ROADMAP.md`'s own
    M15 wording) is a series of these, which is only meaningful if each one
    is anchored to when its `current_value` was actually computed.

    `delta`/`is_drifting` are computed properties over `baseline_value`/
    `current_value`/`threshold` -- the same "derive, don't duplicate"
    choice `FreshnessReport.is_stale` makes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_name: str = Field(min_length=1)
    evaluated_at: UtcDatetime
    """When `current_value` was computed -- supplied by the caller (the
    same evaluation run that produced `current_value`), never read from the
    wall clock inside `monitoring.drift`. Mirrors `FreshnessReport.checked_at`
    for the same reason: a report with no anchor cannot be placed in a
    time series, which is the entire point of "drift over time"."""
    baseline_value: float
    """The value recorded on the promoted run at training time
    (`experiment.ports.ExperimentRun.metrics`) -- never recomputed here."""
    current_value: float
    """A freshly computed value over recent data, supplied by the caller's
    own real evaluation call (`monitoring.drift`'s own module docstring
    has the reasoning for why this module never computes it itself)."""
    threshold: float = Field(ge=0.0)
    """Maximum tolerated `abs(delta)` before this is reported as drifting
    -- a configured value (`config.settings.MonitoringSettings`), not a
    fixed constant."""

    @property
    def delta(self) -> float:
        return self.current_value - self.baseline_value

    @property
    def is_drifting(self) -> bool:
        return abs(self.delta) > self.threshold


@runtime_checkable
class MetricsSink(Protocol):
    """Where an emitted metric goes. `runtime_checkable`, the same pattern
    `risk.staking.StakingPolicy`/`risk.gate.RiskRule` already establish for
    an externally-implementable domain interface -- a future Prometheus or
    StatsD sink is a new implementation, never a change to any call site
    that already emits through this Protocol.
    """

    def emit(self, name: str, value: float, *, tags: Mapping[str, str]) -> None:
        """Record one metric observation. `tags` carries dimensions a real
        backend would key on (e.g. `{"dataset": "market_odds"}` or
        `{"model_version": "..."}`), passed explicitly rather than
        defaulted so a caller cannot forget them by omission."""

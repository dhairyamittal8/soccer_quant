"""Model performance drift over time (Milestone 15 commit 3).

**Model-performance drift, not data/feature drift.** `docs/ROADMAP.md`'s
own M15 wording separates the two: "data freshness monitoring" (commit 2,
`monitoring.freshness`, dataset *recency*) and "model performance drift
*over time*" (this module, calibration *quality*) are named as two
different checks, not one. This module reports whether a model's
calibration metrics (Brier score, log loss, Ranked Probability Score --
`models.evaluation.SourceEvaluation`'s own fields) have moved away from
their training-time baseline; it says nothing about whether the
*inputs* feeding that model have shifted distribution (population
stability, covariate drift). Nothing in this codebase computes a feature-
distribution statistic today, and inventing one is real, separate work
this milestone was not scoped for -- ROADMAP's own governing rule against
pulling a later milestone's scope forward applies here just as it did to
M6/M10/M12's own "not built, and explicitly not this milestone's job"
sections.

**No generic model-loading mechanism exists, and this module does not add
one.** `registry.ports.ModelRegistryEntry.artifact_uri` is deliberately an
opaque pointer, "never opened or validated" (M13's own completion note,
"premature infrastructure §8.7 warns against"). Re-running an arbitrary
promoted model to get a fresh probability set would require exactly the
generic loader M13 declined to build. Instead this module follows
`models/tracking.py`'s own established shape precisely: it wraps an
*already-computed* evaluation the caller produced with its own real
`models.evaluation.evaluate_match_winner_source()` (or
`backtest.engine.evaluate()`) call -- composing existing modules, never a
parallel evaluation pipeline of its own.

**`evaluated_at` is supplied by every caller, never read from the wall
clock internally** -- the same discipline `monitoring.freshness`'s
`as_of` already establishes, for the same reason: a drift check is only
trivially testable, and only placeable in a "drift over time" series
(`monitoring.ports.DriftReport`'s own docstring), if "when" is a
parameter rather than an ambient global.

**A configured-but-unresolvable metric fails loudly; a real metric
movement never does.** `thresholds` names exactly which metrics must be
compared. If either `current`/`baseline` is missing a metric `thresholds`
names, that is a configuration error (a typo, a baseline that never
recorded the metric, a fresh evaluation that computed the wrong set) --
raised via `core.exceptions.DomainError` rather than silently skipped,
because a silently-skipped check is a monitoring gap indistinguishable
from "everything is fine." A large or small `delta` for a metric that
*was* resolved is never an error -- `DriftReport.is_drifting` reports it,
matching `monitoring.ports.FreshnessReport`'s own "staleness is data, not
an error" precedent exactly.
"""

from __future__ import annotations

from collections.abc import Mapping

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.types import UtcDatetime
from soccer_quant.experiment.ports import ExperimentTracker
from soccer_quant.monitoring.ports import DriftReport


def detect_drift(
    metric_name: str,
    current_value: float,
    baseline_value: float,
    *,
    threshold: float,
    evaluated_at: UtcDatetime,
) -> DriftReport:
    """One metric's drift report -- a direct, pure construction of
    `DriftReport`; `delta`/`is_drifting` are that type's own computed
    properties, never re-derived here."""
    return DriftReport(
        metric_name=metric_name,
        evaluated_at=evaluated_at,
        baseline_value=baseline_value,
        current_value=current_value,
        threshold=threshold,
    )


def detect_drift_all(
    current: Mapping[str, float],
    baseline: Mapping[str, float],
    *,
    thresholds: Mapping[str, float],
    evaluated_at: UtcDatetime,
) -> tuple[DriftReport, ...]:
    """`detect_drift` for every metric `thresholds` configures, in its own
    iteration order.

    Args:
        current: A freshly computed evaluation's metrics (e.g.
            `{"brier_score": ..., "log_loss": ...}` from
            `models.evaluation.SourceEvaluation.backtest`), supplied by the
            caller's own real evaluation call -- never computed here.
        baseline: The promoted run's training-time metrics
            (`experiment.ports.ExperimentRun.metrics`) -- never recomputed
            here either. `drift_against_baseline` is the convenience that
            resolves this from a real `ExperimentTracker` for the common
            case.
        thresholds: Which metrics to check and how much movement each
            tolerates (`config.settings.MonitoringSettings`, configuration
            not code, the same property `StakingSettings`/
            `MonitoringSettings.freshness_max_age` already establish). Every
            key here must resolve in *both* `current` and `baseline`.
        evaluated_at: Passed straight through to every `DriftReport`, so
            every report in the returned tuple shares one consistent
            evaluation instant.

    Raises:
        DomainError: If a metric named in `thresholds` is absent from
            `current` or from `baseline` -- a configuration error (see the
            module docstring), not a drift finding.
    """
    reports: list[DriftReport] = []
    for metric_name, threshold in thresholds.items():
        if metric_name not in current:
            raise DomainError(
                f"drift check configured for metric {metric_name!r}, but the current "
                "evaluation has no such metric -- check the evaluation call that produced "
                "`current` computes it"
            )
        if metric_name not in baseline:
            raise DomainError(
                f"drift check configured for metric {metric_name!r}, but the baseline "
                "has no such metric -- check the promoted run actually recorded it"
            )
        reports.append(
            detect_drift(
                metric_name,
                current[metric_name],
                baseline[metric_name],
                threshold=threshold,
                evaluated_at=evaluated_at,
            )
        )
    return tuple(reports)


def drift_against_baseline(
    run_id: str,
    current: Mapping[str, float],
    *,
    tracker: ExperimentTracker,
    thresholds: Mapping[str, float],
    evaluated_at: UtcDatetime,
) -> tuple[DriftReport, ...]:
    """`detect_drift_all` with the baseline resolved from a real
    `ExperimentTracker` -- the composition helper for the common case,
    mirroring `models.tracking.track_training_run`'s own "wrap the
    existing flow, add no parallel one" discipline exactly.

    Args:
        run_id: The training run whose recorded metrics are the baseline
            -- typically `registry.ports.ModelRegistryEntry.experiment_run_id`
            for the model version currently live, resolved by the caller
            the same two-lookup way `docs/ROADMAP.md`'s M13 section already
            documents ("`registry.require(model_version)
            .experiment_run_id`, then `tracker.require(run_id)`"). This
            module takes `run_id` directly rather than a `model_version` +
            `ModelRegistry` pair, so it depends on exactly one port
            (`ExperimentTracker`) rather than two.
        current, thresholds, evaluated_at: See `detect_drift_all`.

    Raises:
        ExperimentRunError: If `run_id` is not recorded --
            `ExperimentTracker.require`'s own existing failure mode,
            reused rather than re-implemented.
        DomainError: See `detect_drift_all`.
    """
    baseline = tracker.require(run_id).metrics
    return detect_drift_all(current, baseline, thresholds=thresholds, evaluated_at=evaluated_at)

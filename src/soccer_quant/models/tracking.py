"""Wires a model's real fit + evaluation flow into `experiment.ExperimentTracker`
(M13 commit 3; ADR-0011; `docs/ARCHITECTURE.md` §8.7-§8.8).

One generic function, `track_training_run`, rather than a per-model-family
wrapper. Every model family's own `fit()` differs (`bayesian.fit` takes
`random_seed`; `gbm.fit` takes `num_leaves`/`learning_rate`/.../`seed`;
`dixon_coles.fit` takes `decay_reference`/`xi`; `poisson.fit` and
`elo_baseline.fit` take no configuration at all), and this module has no
need to know any of that: the caller already has a `fit()` call and an
`evaluate_match_winner_source()` call in hand (or will, once a real training
pipeline exists — `pipelines/` is still Milestone 1 scaffolding, per its own
docstring), and composes them into one zero-argument callable returning the
metrics to record. `track_training_run` is purely the bookkeeping around
that call: timestamps, status, and `tracker.record()`. This is the reuse
`docs/ROADMAP.md`'s M13 commit 3 scope calls for, not a parallel training
pipeline -- no model-specific import (no `lightgbm`, no `pymc`) enters this
module at all.

No `model_version` field appears here because `ExperimentRun` (Commit 1) has
none -- only `run_id` and `model_family`. A model_version is bestowed on
promotion to the registry (Commit 4, out of this commit's scope per the
roadmap); an experiment run is one training *attempt*, most of which are
never promoted (ADR-0011's own reasoning for keeping the two Protocols
separate). Nothing here is redesigned to add one.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from soccer_quant.experiment.ports import (
    ConfigValue,
    ExperimentRun,
    ExperimentStatus,
    ExperimentTracker,
)


def track_training_run(
    tracker: ExperimentTracker,
    *,
    run_id: str,
    model_family: str,
    dataset_version_id: str,
    feature_set_version: str,
    train_and_evaluate: Callable[[], Mapping[str, float]],
    config: Mapping[str, ConfigValue] | None = None,
    random_seed: int | None = None,
) -> ExperimentRun:
    """Run `train_and_evaluate`, then record exactly one `ExperimentRun`.

    Args:
        tracker: Where the run is recorded.
        run_id: This attempt's identifier -- see `ExperimentTracker.record`'s
            own contract for what reusing one across different contents does.
        model_family: Which model this run is training -- e.g.
            `"lightgbm_match_winner"`, free text per `ExperimentRun`'s own
            docstring.
        dataset_version_id: The exact Gold snapshot `train_and_evaluate`
            trains and evaluates against (`data.storage.ports
            .DatasetVersionRepository`'s own `version_id`).
        feature_set_version: The Feature Store definition version
            `train_and_evaluate`'s inputs were assembled under.
        train_and_evaluate: The caller's own composition of a real `fit()`
            call and a real evaluation call (typically
            `models.evaluation.evaluate_match_winner_source`, or backtest
            metrics derived from it) into a zero-argument callable returning
            the metrics to record on success. This function does not call
            `fit()` itself, nor interpret what `train_and_evaluate` does --
            it only times the call and records the outcome.
        config: The hyperparameters `train_and_evaluate`'s own `fit()` call
            was given -- e.g. `gbm.fit`'s `num_leaves`/`learning_rate`.
            `None` (the default) records as `{}`, valid for a model family
            with no tunable hyperparameters (`poisson.fit`, `elo_baseline.fit`).
        random_seed: Mirrors `bayesian.fit`'s and `gbm.fit`'s own
            `random_seed`/`seed` parameters. `None` for a deterministic fit.

    Returns:
        The `ExperimentRun` that was recorded -- `COMPLETED` with
        `train_and_evaluate`'s returned metrics on success, or `FAILED` with
        empty metrics if `train_and_evaluate` raised.

    Raises:
        Whatever `train_and_evaluate` itself raises, unchanged, after a
        `FAILED` run recording it. A training attempt that fails is still a
        real event `docs/ARCHITECTURE.md` §8.8's audit trail should show --
        it is not silently swallowed here, only recorded and then let through,
        exactly as if this wrapper were not present.
        ImmutabilityError: Via `tracker.record`, if `run_id` was already
            recorded with different contents.
    """
    resolved_config: Mapping[str, ConfigValue] = config if config is not None else {}
    started_at = datetime.now(UTC)

    try:
        metrics = train_and_evaluate()
    except Exception:
        tracker.record(
            ExperimentRun(
                run_id=run_id,
                model_family=model_family,
                started_at=started_at,
                finished_at=datetime.now(UTC),
                status=ExperimentStatus.FAILED,
                dataset_version_id=dataset_version_id,
                feature_set_version=feature_set_version,
                config=resolved_config,
                random_seed=random_seed,
                metrics={},
            )
        )
        raise

    run = ExperimentRun(
        run_id=run_id,
        model_family=model_family,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        status=ExperimentStatus.COMPLETED,
        dataset_version_id=dataset_version_id,
        feature_set_version=feature_set_version,
        config=resolved_config,
        random_seed=random_seed,
        metrics=metrics,
    )
    tracker.record(run)
    return run

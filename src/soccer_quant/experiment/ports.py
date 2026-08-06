"""Experiment tracking: what training attempts must be recorded as, and how.

See ADR-0011 and `docs/ARCHITECTURE.md` §8.7/§8.8. `ExperimentRun` is the
record of one training attempt — successful or not. Most attempts (a
hyperparameter sweep's losing trials, a run that crashed) are never promoted
to a `registry.ModelRegistry` entry; this module is the one place their
config, seed, and data lineage are recorded at all, so a sweep remains
auditable even when nearly all of it is discarded.

No Postgres, no concrete backend here — the interface lands first, per
ADR-0011, the same staging `data/storage/ports.py`'s Protocols went through
in M2 before M7's Postgres backend.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from soccer_quant.core.types import UtcDatetime

type ConfigValue = float | int | str | bool | None
"""One hyperparameter's value. Matches `data.feature_store.ports.FeatureValue`'s
own shape: the flat, JSON-safe leaves a training config's fields actually take
(`num_leaves=63`, `learning_rate=0.05`, `seed=42`, ...), not an arbitrarily
nested config object this layer would have to interpret."""


class ExperimentStatus(StrEnum):
    """The two terminal states a training attempt can end in.

    No `RUNNING` member: a fit that has not yet finished has nothing
    reproducible to record yet (no metrics, possibly no final config), and
    this module records completed attempts, not a live progress feed. A
    long-running fit that needs in-flight visibility is real future work,
    sized against a need that does not exist yet — every model in this
    codebase currently fits synchronously and returns.
    """

    COMPLETED = "completed"
    FAILED = "failed"


class ExperimentRun(BaseModel):
    """One training attempt, successful or not.

    The unit experiment tracking exists to make reproducible
    (`docs/ARCHITECTURE.md` §8.8): given a run, its exact data version,
    feature version, hyperparameters, and seed are all present, so re-running
    it means re-supplying only those recorded values, not reconstructing them
    from memory or a script's current (possibly since-changed) defaults.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(min_length=1)
    model_family: str = Field(min_length=1)
    """Which model this run trained -- e.g. `"lightgbm_match_winner"`,
    `"bayesian_hierarchical_poisson"`. Free text, matching how
    `Prediction.model_version` and `models/evaluation.py`'s `name` are
    already free text elsewhere in this codebase, rather than a new enum
    invented ahead of a second consumer that would validate its members."""

    started_at: UtcDatetime
    finished_at: UtcDatetime
    status: ExperimentStatus

    dataset_version_id: str = Field(min_length=1)
    """FK to `data.storage.ports.DatasetVersionRepository`'s own
    `version_id` -- the exact Gold snapshot this run trained on."""

    feature_set_version: str = Field(min_length=1)
    """Matches `Prediction.feature_set_version` exactly -- the Feature Store
    definition version this run's inputs were assembled under."""

    config: Mapping[str, ConfigValue] = {}
    """The hyperparameters this run was called with -- e.g. `gbm.fit`'s
    `num_leaves`/`learning_rate`/`min_data_in_leaf`, or `bayesian.fit`'s
    sampler settings. Empty is valid for a model with no tunable
    hyperparameters."""

    random_seed: int | None = None
    """Mirrors `bayesian.fit`'s existing `random_seed: int | None = None`
    and `gbm.fit`'s existing `seed: int = 42` -- nullable because not every
    fit is stochastic."""

    metrics: Mapping[str, float] = {}
    """Validation metrics recorded once the run finished. Empty is valid,
    in particular for a `FAILED` run that never reached evaluation."""


@runtime_checkable
class ExperimentTracker(Protocol):
    """The record of every training attempt, promoted or not.

    Lives in Postgres once a concrete backend exists (ADR-0005): small,
    relational, and read far less often than written, which is exactly the
    metadata workload ADR-0005 reserves for Postgres rather than the
    Parquet lake.
    """

    def record(self, run: ExperimentRun) -> None:
        """Record a training attempt.

        Raises:
            ImmutabilityError: If a different run is already recorded under
                this `run_id`. A run identifier that could be reused would
                let two different attempts disagree about their own history
                while both claim reproducibility -- the exact failure
                `DatasetVersionRepository.register`'s own immutability check
                exists to prevent for dataset versions.

        An identical re-submission (the same run recorded twice, e.g. a
        retried write after a transient failure) is a no-op, not an error.
        """

    def get(self, run_id: str) -> ExperimentRun | None:
        """Look up a run, or `None` if there is no such run."""

    def require(self, run_id: str) -> ExperimentRun:
        """Look up a run, failing loudly if it is absent.

        Raises:
            ExperimentRunError: If no such run is recorded.

        For a `registry.ModelRegistryEntry` resolving its own
        `experiment_run_id`: a registry entry that cannot find its own
        provenance is a bug in the registry's own consistency, not an
        absence to shrug off with `None`.
        """

    def iter_runs(self, *, model_family: str | None = None) -> Iterator[ExperimentRun]:
        """Every recorded run, oldest first, optionally filtered to one
        `model_family`.

        Ordered oldest-first for the same reason `BronzeRepository.iter_batches`
        is: reviewing a hyperparameter sweep in the order its trials actually
        ran is how a drifting metric across the sweep becomes visible at all.

        Returns an iterator rather than a list: a full sweep's-worth of runs
        is unnecessary to materialise when most callers scan, not collect.
        """

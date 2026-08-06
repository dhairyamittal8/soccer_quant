"""Model registry: what a promoted, production-eligible model must be
recorded as, and how.

See ADR-0011 and `docs/ARCHITECTURE.md` §8.7/§8.8. A `ModelRegistryEntry` is
the thing `core.predictions.Prediction.model_version` names -- this module's
job is to make that string a checkable identity with real provenance behind
it, rather than an unenforced convention a caller happens to spell
consistently.

No Postgres, no concrete backend here -- see `experiment/ports.py`'s
docstring for why the interface lands first.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from soccer_quant.core.types import UtcDatetime


class ModelRegistryEntry(BaseModel):
    """One promoted model, addressable by the `model_version` string a
    `Prediction` carries.

    Deliberately thin: reproducibility detail (data version, feature
    version, config, seed) lives once, on the `experiment.ExperimentRun`
    this entry references by `experiment_run_id`, not copied here too. A
    registry entry that disagreed with its own experiment run about its
    seed or config would be exactly the kind of self-inconsistency
    `ImmutabilityError` exists to prevent elsewhere in this codebase (see
    ADR-0011).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_version: str = Field(min_length=1)
    """The exact string `Prediction.model_version` and `models/evaluation.py`'s
    `name` parameter already use."""

    model_family: str = Field(min_length=1)
    """Matches `experiment.ExperimentRun.model_family` -- which model this
    version is an instance of."""

    experiment_run_id: str = Field(min_length=1)
    """FK to `experiment.ExperimentTracker`'s own `run_id` -- the training
    attempt that produced this entry's artifact."""

    registered_at: UtcDatetime

    artifact_uri: str = Field(min_length=1)
    """An opaque pointer to wherever the trained object itself lives (a
    local path today; object storage or a model server later). This module
    does not open, validate, or interpret it -- deciding that scheme ahead of
    a concrete consumer is the premature infrastructure ADR-0011 and
    `docs/ARCHITECTURE.md` §8.7 both warn against; M14 is that consumer."""


@runtime_checkable
class ModelRegistry(Protocol):
    """The registry of promoted models -- metadata, not the artifacts
    themselves.

    Lives in Postgres once a concrete backend exists (ADR-0005), same
    reasoning as `DatasetVersionRepository`: small, relational, and the
    thing that must stay consistent if anything does.
    """

    def register(self, entry: ModelRegistryEntry) -> None:
        """Record a newly promoted model.

        Raises:
            ImmutabilityError: If a different entry is already registered
                under this `model_version`. A `model_version` that could be
                reused would let two different Predictions each cite it
                while meaning different weights -- the exact failure
                `DatasetVersionRepository.register`'s own immutability check
                exists to prevent for dataset versions.

        An identical re-submission is a no-op, not an error.
        """

    def get(self, model_version: str) -> ModelRegistryEntry | None:
        """Look up a registered model, or `None` if there is no such version."""

    def require(self, model_version: str) -> ModelRegistryEntry:
        """Look up a registered model, failing loudly if it is absent.

        Raises:
            ModelRegistryError: If no such model_version is registered.

        For a caller that cannot proceed without it -- a pricing pipeline
        pinned to a model_version that turns out not to exist must stop, not
        silently fall back to whatever is available.
        """

    def latest(self, model_family: str) -> ModelRegistryEntry | None:
        """The most recently registered entry for a model family.

        For live pipelines, which legitimately want the current model.

        **Not for backtests or reproducible runs**, for the same reason
        `DatasetVersionRepository.latest()` carries the identical warning: a
        run that resolves "latest" at execution time is not reproducible,
        since re-running it tomorrow may resolve a different entry with
        nothing in the run's own record showing that it did.
        """

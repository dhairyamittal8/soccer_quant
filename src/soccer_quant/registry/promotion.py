"""Promotion: turning a successful `ExperimentRun` into a registered,
citable `model_version` (M13 commit 4; ADR-0011; `docs/ARCHITECTURE.md`
§8.7-§8.8).

This is the one place a `model_version` comes into existence. ADR-0011's
two-Protocol split is what makes that true: `ExperimentTracker` records
every training *attempt* -- a sweep's losing trials, a run that crashed --
and most attempts are never promoted, so an attempt cannot be born already
carrying a production-eligible identity. `ModelRegistryEntry` records the
subset that were, and it already carries both `model_version` and the
`experiment_run_id` it came from. No field is added to either Protocol
here; promotion is a function over the two interfaces exactly as Commit 1
defined them.

**How `run_id` and `model_version` relate.** They are separate identifiers
for two different things, joined by `ModelRegistryEntry.experiment_run_id`:

- `run_id` names one training attempt, promoted or not. Its scope is the
  experiment tracker.
- `model_version` names one promoted model, and is the string a
  `core.predictions.Prediction` cites. Its scope is the registry, and the
  wider system downstream of it.

The mapping is one-way and at most one-to-one in the direction that
matters: every registered entry names exactly one run it came from, so
"which data, config, and seed produced the model behind this Prediction"
is a single lookup (`registry.require(model_version).experiment_run_id`,
then `tracker.require(run_id)`) rather than an archaeology project --
which is precisely the reproducibility §8.8 requires. The reverse
direction is not constrained to be unique by this module and is not
claimed to be: nothing stops a caller promoting one run under a second
`model_version` (a rename, a re-publication), and both entries would
truthfully cite the same run.

`derive_model_version` supplies the default binding -- `"{model_family}-{run_id}"`
-- so that a caller who does not care to name a model still gets a stable,
reproducible identity derived from the run itself rather than from a clock
or a counter. An explicit `model_version` overrides it, matching the
free-text names this codebase's existing sources already use
(`"lightgbm_v1"`, `"poisson_v1"`; see `models/evaluation.py`). Either way
`ModelRegistry.register`'s immutability check is the backstop: reusing one
`model_version` for a different run or artifact raises rather than
silently repointing what a Prediction already cited.
"""

from __future__ import annotations

from datetime import UTC, datetime

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.types import UtcDatetime
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus, ExperimentTracker
from soccer_quant.registry.ports import ModelRegistry, ModelRegistryEntry


def derive_model_version(run: ExperimentRun) -> str:
    """The default `model_version` for a run: `"{model_family}-{run_id}"`.

    Deterministic and derived purely from the run, so promoting the same
    run twice proposes the same identity rather than a clock- or
    counter-dependent one -- the same reason `core.identifiers` derives
    canonical IDs from natural keys instead of allocating them.
    """
    return f"{run.model_family}-{run.run_id}"


def promote(
    run: ExperimentRun,
    *,
    registry: ModelRegistry,
    artifact_uri: str,
    model_version: str | None = None,
    registered_at: UtcDatetime | None = None,
) -> ModelRegistryEntry:
    """Register `run`'s trained model as a citable `model_version`.

    Args:
        run: The training attempt being promoted. Must have finished
            `COMPLETED` -- see Raises.
        registry: Where the resulting entry is registered.
        artifact_uri: Opaque pointer to the trained object, per
            `ModelRegistryEntry.artifact_uri`. This module does not open,
            validate, or interpret it, and builds no artifact storage --
            explicitly out of scope per ADR-0011's own non-goals.
        model_version: The identity to register under. Defaults to
            `derive_model_version(run)`.
        registered_at: When the promotion happened. Defaults to now.

    Returns:
        The registered `ModelRegistryEntry`. Re-promoting an identical
        promotion (same version, family, run, and artifact) returns the
        entry already registered, unchanged -- including its original
        `registered_at`, which is when the promotion actually first
        happened. Without that check a caller retrying a promotion would
        collide with itself purely on a second clock reading, which is a
        different event from the genuine conflict
        `ModelRegistry.register`'s immutability check exists to catch.

    Raises:
        DomainError: If `run.status` is not `COMPLETED`. Promoting a
            `FAILED` attempt would put a `model_version` behind a model
            that never finished training, and every Prediction citing it
            would be claiming a provenance that does not exist. This is a
            bug in the caller, not bad data -- `DomainError`'s own remit.
        ImmutabilityError: Via `registry.register`, if this
            `model_version` is already registered against a *different*
            run or artifact.
    """
    if run.status is not ExperimentStatus.COMPLETED:
        raise DomainError(
            f"cannot promote experiment run {run.run_id!r}: status is {run.status.value!r}, "
            f"not {ExperimentStatus.COMPLETED.value!r}"
        )

    version = model_version if model_version is not None else derive_model_version(run)
    entry = ModelRegistryEntry(
        model_version=version,
        model_family=run.model_family,
        experiment_run_id=run.run_id,
        registered_at=registered_at if registered_at is not None else datetime.now(UTC),
        artifact_uri=artifact_uri,
    )

    existing = registry.get(version)
    if existing is not None and _is_same_promotion(existing, entry):
        return existing

    registry.register(entry)
    return entry


def _is_same_promotion(existing: ModelRegistryEntry, proposed: ModelRegistryEntry) -> bool:
    """Whether two entries describe the same promotion, ignoring only
    `registered_at`.

    Every identity-bearing field must match. `registered_at` is excluded
    precisely because it is the one field a retry of the same promotion
    legitimately differs on.
    """
    return (
        existing.model_version == proposed.model_version
        and existing.model_family == proposed.model_family
        and existing.experiment_run_id == proposed.experiment_run_id
        and existing.artifact_uri == proposed.artifact_uri
    )


def promote_run_id(
    run_id: str,
    *,
    tracker: ExperimentTracker,
    registry: ModelRegistry,
    artifact_uri: str,
    model_version: str | None = None,
    registered_at: UtcDatetime | None = None,
) -> ModelRegistryEntry:
    """`promote`, for a caller holding a `run_id` rather than the run itself.

    Resolves the run through `tracker.require` first, so a promotion naming
    a run that was never recorded fails at the dangling reference rather
    than registering an entry whose `experiment_run_id` points at nothing.

    Raises:
        ExperimentRunError: Via `tracker.require`, if no such run is
            recorded.
        DomainError, ImmutabilityError: Per `promote`.
    """
    return promote(
        tracker.require(run_id),
        registry=registry,
        artifact_uri=artifact_uri,
        model_version=model_version,
        registered_at=registered_at,
    )

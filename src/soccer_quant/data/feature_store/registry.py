"""The feature definition registry (§5.6): named, versioned records of what
a feature set means and how it was produced.

Mirrors `storage.ports.DatasetVersion`/`DatasetVersionRepository`
deliberately, not coincidentally. Both answer the same shape of question —
"what exactly does this identifier refer to, and can it ever refer to
something else" — for the two halves of reproducibility §5.6 names: a
`DatasetVersion` pins *which rows* a snapshot contains, a
`FeatureDefinition` pins *what a feature means and how it was computed*. A
model trained on `features_v3` needs both held immutable to be
reproducible.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol, Self, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from soccer_quant.core.identifiers import EntityType
from soccer_quant.core.types import UtcDatetime


class FeatureDefinition(BaseModel):
    """One named, versioned feature set: what it computes, from what, and
    with which transformation code.

    Frozen and keyed by `(name, version)`, matching `DatasetVersion`'s own
    immutable-once-registered contract — see `FeatureDefinitionRepository
    .register`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    description: str = Field(min_length=1)

    entity_type: EntityType
    """Which kind of entity these features are computed for — e.g. `FIXTURE`
    for match-level features such as rest days or recent form."""

    feature_names: tuple[str, ...] = Field(min_length=1)
    """The feature columns this definition produces, e.g. `("rest_days",)`.

    Declared here rather than left implicit in the transform's code so a
    `FeatureFrame`'s rows can be checked against what was actually
    registered — see `validate_frame`.
    """

    source_entity_types: tuple[EntityType, ...] = ()
    """Which Silver entity types this definition reads.

    "Which raw tables they read" per §5.6 — documentation and lineage, not
    an enforced constraint: nothing here stops a transform from reading
    something it did not declare, since that would require inspecting the
    transform's code rather than trusting its author.
    """

    transformation_version: str = Field(min_length=1)
    """Code version of the transform that produced this definition's values.

    Distinct from `version`, which identifies the *definition* — its names
    and semantics. A bug fix to the transform that leaves the feature's
    meaning unchanged bumps this, not `version`, so a semantically
    unchanged definition is not made to look like a new feature.
    """

    created_at: UtcDatetime

    @model_validator(mode="after")
    def _check_feature_names_are_unique(self) -> Self:
        """Reject a definition that would silently drop a column.

        A `FeatureFrame` row is a `Mapping[str, FeatureValue]` keyed by
        name — a duplicate in `feature_names` cannot even be represented in
        one row, so catching it here is cheaper than discovering it as a
        row quietly missing a value downstream.
        """
        if len(set(self.feature_names)) != len(self.feature_names):
            raise ValueError(f"duplicate feature names in {self.feature_names}")
        return self


def validate_frame_columns(definition: FeatureDefinition, feature_names: Iterable[str]) -> None:
    """Check a computed frame's column set matches what was registered.

    Raises:
        ValueError: If `feature_names` (typically a `FeatureRow.values`
            mapping's keys) disagrees with `definition.feature_names` —
            either would silently ship a column a model was never told
            about, or silently drop one it was.
    """
    computed = set(feature_names)
    declared = set(definition.feature_names)
    if computed != declared:
        raise ValueError(
            f"{definition.name} v{definition.version} declares {sorted(declared)} "
            f"but the computed row has {sorted(computed)}"
        )


@runtime_checkable
class FeatureDefinitionRepository(Protocol):
    """The registry of feature definitions — metadata, not data.

    Lives in Postgres alongside `DatasetVersionRepository` for the same
    reason (ADR-0005's storage split): small, relational, and the thing
    that must stay consistent if anything does.
    """

    def register(self, definition: FeatureDefinition) -> None:
        """Record a newly defined feature set.

        Raises:
            ImmutabilityError: If a different definition is already
                registered under this `(name, version)`. A definition that
                could be redefined in place would let `features_v3` mean
                one thing for a model trained last week and another for
                one trained today — the exact ambiguity §5.6 exists to
                prevent.
        """

    def get(self, name: str, version: str) -> FeatureDefinition | None:
        """Look up a definition, or `None` if no such `(name, version)` exists."""

    def require(self, name: str, version: str) -> FeatureDefinition:
        """Look up a definition, failing loudly if it is absent.

        Raises:
            RecordNotFoundError: If no such `(name, version)` is registered.

        Mirrors `DatasetVersionRepository.require`: for callers — chiefly
        the feature store's own build pipeline — that cannot proceed
        without the definition they were asked to compute.
        """

    def latest(self, name: str) -> FeatureDefinition | None:
        """The most recently registered version of a named feature set.

        For interactive and exploratory use. **Not for a training run or a
        backtest** — as with `DatasetVersionRepository.latest`, a run that
        resolves "latest" at execution time is not reproducible; those
        callers resolve a version once and pin it with `require` thereafter.
        """

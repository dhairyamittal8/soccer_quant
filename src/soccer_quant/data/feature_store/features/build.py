"""Shared build wiring for every feature module in this package: register
the definition, compute one row per entity through a point-in-time view of
`Fixture`/`MatchResult`, and assemble the result as one `FeatureFrame`.

Registration happens here rather than being left to each call site so that
publishing a frame can never race ahead of registering what it conforms
to — a build function that forgot to call `FeatureDefinitionRepository
.register` would still work today and break only the first time a caller
tried to resolve the definition, which is exactly the kind of omission
this centralizes away.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.feature_store.ports import (
    FeatureFrame,
    FeatureRow,
    FeatureValue,
    PointInTimeView,
)
from soccer_quant.data.feature_store.registry import (
    FeatureDefinition,
    FeatureDefinitionRepository,
    validate_frame_columns,
)
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.storage.ports import RecordRepository

type TeamFeatureTransform = Callable[
    [PointInTimeView[Fixture], PointInTimeView[MatchResult], CanonicalId],
    Mapping[str, FeatureValue] | None,
]
"""A per-team transform: given point-in-time views and a team's canonical
ID, either the feature values for that team or `None` if nothing was
computable — e.g. a team with no finished matches in its history yet.
"""


def build_feature_frame(
    definition: FeatureDefinition,
    compute: TeamFeatureTransform,
    *,
    fixtures: RecordRepository[Fixture],
    results: RecordRepository[MatchResult],
    definitions: FeatureDefinitionRepository,
    entity_ids: Sequence[CanonicalId],
    as_of: UtcDatetime,
) -> FeatureFrame:
    """Register `definition`, compute `compute` for each entity, and return
    the assembled `FeatureFrame`.

    `definitions.register` is idempotent (`FeatureDefinitionRepository
    .register`'s own contract), so calling this repeatedly with the same
    `definition` — the normal shape of a scheduled rebuild — registers it
    once and is a no-op thereafter.
    """
    definitions.register(definition)

    fixture_view = PointInTimeView(fixtures, as_of)
    result_view = PointInTimeView(results, as_of)

    rows = []
    for entity_id in entity_ids:
        values = compute(fixture_view, result_view, entity_id)
        if values is None:
            continue
        validate_frame_columns(definition, values.keys())
        rows.append(FeatureRow(entity_id=entity_id, values=values))

    return FeatureFrame(
        feature_set=definition.name,
        feature_set_version=definition.version,
        as_of=as_of,
        rows=tuple(rows),
    )

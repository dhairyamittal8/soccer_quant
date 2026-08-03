"""Shared build wiring for every feature module in this package: register
the definition, compute one row per entity through a point-in-time view of
`Fixture` and a second Silver repository, and assemble the result as one
`FeatureFrame`.

Registration happens here rather than being left to each call site so that
publishing a frame can never race ahead of registering what it conforms
to — a build function that forgot to call `FeatureDefinitionRepository
.register` would still work today and break only the first time a caller
tried to resolve the definition, which is exactly the kind of omission
this centralizes away.

Generic in the second repository's record type — `MatchResult` for
`recent_form`/`rest_and_scheduling`/`home_away`'s team-history join,
`TeamRating` for `elo`'s pre-match rating lookup — rather than one
`build_feature_frame` per pairing, since the wiring (register once, view
both repositories at the same `as_of`, validate the computed columns, skip
entities with nothing computable) does not depend on which second entity
type a transform reads.

`assemble_feature_frame` is the part of that wiring that does not depend on
*how many* point-in-time views a transform needs, only on being handed one
already-bound per-entity callable — factored out (M7) so `xg_form.py`,
which reads two secondary Silver types at once and so cannot use
`build_feature_frame`'s one-`Fixture`-plus-one-other generic, can still
share the register/loop/validate/assemble logic instead of duplicating it.
`build_feature_frame` itself is unchanged behaviourally; it now simply
delegates to this.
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
from soccer_quant.data.schemas.envelope import CanonicalRecord
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.storage.ports import RecordRepository

type TeamFeatureTransform[SecondaryT: CanonicalRecord] = Callable[
    [PointInTimeView[Fixture], PointInTimeView[SecondaryT], CanonicalId],
    Mapping[str, FeatureValue] | None,
]
"""A per-entity transform: given point-in-time views over `Fixture` and one
other Silver record type, plus an entity's canonical ID (a team for the
existing history-based feature sets, a fixture for `elo`), either the
feature values for that entity or `None` if nothing was computable — e.g.
a team with no finished matches in its history yet, or a fixture whose
teams have no rating history yet.
"""

type EntityFeatureTransform = Callable[[CanonicalId], Mapping[str, FeatureValue] | None]
"""A per-entity transform already bound to whatever point-in-time view(s)
it reads — the shape `assemble_feature_frame` needs, regardless of how many
secondary Silver types the caller's own transform reads."""


def assemble_feature_frame(
    definition: FeatureDefinition,
    compute_one: EntityFeatureTransform,
    *,
    definitions: FeatureDefinitionRepository,
    entity_ids: Sequence[CanonicalId],
    as_of: UtcDatetime,
) -> FeatureFrame:
    """Register `definition`, compute `compute_one` for each entity, and
    return the assembled `FeatureFrame`.

    `definitions.register` is idempotent (`FeatureDefinitionRepository
    .register`'s own contract), so calling this repeatedly with the same
    `definition` — the normal shape of a scheduled rebuild — registers it
    once and is a no-op thereafter.

    Callers that read exactly one `Fixture` view plus one other Silver
    repository should use `build_feature_frame` instead, which binds
    `compute_one` for them; this lower-level function exists for callers
    (currently only `xg_form.build_feature_frame`) whose own transform
    needs a different set of point-in-time views.
    """
    definitions.register(definition)

    rows = []
    for entity_id in entity_ids:
        values = compute_one(entity_id)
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


def build_feature_frame[
    SecondaryT: CanonicalRecord
](
    definition: FeatureDefinition,
    compute: TeamFeatureTransform[SecondaryT],
    *,
    fixtures: RecordRepository[Fixture],
    results: RecordRepository[SecondaryT],
    definitions: FeatureDefinitionRepository,
    entity_ids: Sequence[CanonicalId],
    as_of: UtcDatetime,
) -> FeatureFrame:
    """Register `definition`, compute `compute` for each entity (via a
    point-in-time view of `Fixture` and one of `results`), and return the
    assembled `FeatureFrame`. See `assemble_feature_frame` for the
    underlying wiring.
    """
    fixture_view = PointInTimeView(fixtures, as_of)
    result_view = PointInTimeView(results, as_of)

    return assemble_feature_frame(
        definition,
        lambda entity_id: compute(fixture_view, result_view, entity_id),
        definitions=definitions,
        entity_ids=entity_ids,
        as_of=as_of,
    )

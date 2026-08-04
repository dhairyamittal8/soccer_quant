"""Tests for soccer_quant.data.feature_store.features.build.

`build_feature_frame` is the wiring every feature module in this package
shares, so what matters here is the wiring itself: the definition gets
registered exactly once even across repeated calls, entities with nothing
computable are omitted rather than given an empty row, and a transform
that disagrees with its own definition's declared columns is caught
rather than silently published.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from soccer_quant.core.exceptions import ImmutabilityError
from soccer_quant.core.identifiers import CanonicalId, EntityType
from soccer_quant.data.feature_store.features.build import build_feature_frame
from soccer_quant.data.feature_store.registry import (
    FeatureDefinition,
    FeatureDefinitionRepository,
)
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.storage.ports import RecordRepository

AS_OF = datetime(2026, 6, 1, tzinfo=UTC)
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _definition(**overrides: Any) -> FeatureDefinition:
    defaults: dict[str, Any] = {
        "name": "double",
        "version": "v1",
        "description": "Twice a placeholder constant, for build-wiring tests.",
        "entity_type": EntityType.TEAM,
        "feature_names": ("doubled",),
        "source_entity_types": (),
        "transformation_version": "1",
        "created_at": T0,
    }
    return FeatureDefinition(**{**defaults, **overrides})


class TestBuildFeatureFrame:
    def test_the_definition_is_registered(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        definitions: FeatureDefinitionRepository,
    ) -> None:
        definition = _definition()

        build_feature_frame(
            definition,
            lambda _f, _r, _entity_id: {"doubled": 2.0},
            fixtures=fixtures,
            results=results,
            definitions=definitions,
            entity_ids=[],
            as_of=AS_OF,
        )

        assert definitions.require("double", "v1") == definition

    def test_registering_the_same_definition_twice_is_a_no_op(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        definitions: FeatureDefinitionRepository,
    ) -> None:
        definition = _definition()

        for _ in range(2):
            build_feature_frame(
                definition,
                lambda _f, _r, _entity_id: {"doubled": 2.0},
                fixtures=fixtures,
                results=results,
                definitions=definitions,
                entity_ids=[],
                as_of=AS_OF,
            )

        # Building twice did not raise, and exactly one definition is
        # stored: a *conflicting* definition under the same name and
        # version is still rejected, which it could not be if the second
        # build had overwritten the first.
        assert definitions.require("double", "v1") == definition
        with pytest.raises(ImmutabilityError):
            definitions.register(_definition(description="something else"))

    def test_an_entity_with_nothing_computable_is_omitted(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        definitions: FeatureDefinitionRepository,
    ) -> None:
        frame = build_feature_frame(
            _definition(),
            lambda _f, _r, _entity_id: None,
            fixtures=fixtures,
            results=results,
            definitions=definitions,
            entity_ids=[arsenal],
            as_of=AS_OF,
        )

        assert frame.rows == ()

    def test_a_computed_row_is_included(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        definitions: FeatureDefinitionRepository,
    ) -> None:
        frame = build_feature_frame(
            _definition(),
            lambda _f, _r, _entity_id: {"doubled": 4.0},
            fixtures=fixtures,
            results=results,
            definitions=definitions,
            entity_ids=[arsenal],
            as_of=AS_OF,
        )

        row = frame.get(arsenal)
        assert row is not None
        assert row.values == {"doubled": 4.0}
        assert frame.feature_set == "double"
        assert frame.feature_set_version == "v1"
        assert frame.as_of == AS_OF

    def test_a_transform_disagreeing_with_its_definition_is_rejected(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        definitions: FeatureDefinitionRepository,
    ) -> None:
        with pytest.raises(ValueError, match="doubled"):
            build_feature_frame(
                _definition(),
                lambda _f, _r, _entity_id: {"wrong_name": 4.0},
                fixtures=fixtures,
                results=results,
                definitions=definitions,
                entity_ids=[arsenal],
                as_of=AS_OF,
            )

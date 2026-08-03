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

from soccer_quant.core.exceptions import ImmutabilityError, RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId, EntityType
from soccer_quant.data.feature_store.features.build import build_feature_frame
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.storage.ports import RecordRepository

AS_OF = datetime(2026, 6, 1, tzinfo=UTC)
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class InMemoryFeatureDefinitionRepository:
    def __init__(self) -> None:
        self.registrations: list[FeatureDefinition] = []
        self._definitions: dict[tuple[str, str], FeatureDefinition] = {}

    def register(self, definition: FeatureDefinition) -> None:
        self.registrations.append(definition)
        key = (definition.name, definition.version)
        existing = self._definitions.get(key)
        if existing is not None:
            if existing != definition:
                raise ImmutabilityError(f"{key} already registered differently")
            return
        self._definitions[key] = definition

    def get(self, name: str, version: str) -> FeatureDefinition | None:
        return self._definitions.get((name, version))

    def require(self, name: str, version: str) -> FeatureDefinition:
        definition = self.get(name, version)
        if definition is None:
            raise RecordNotFoundError(f"no definition {name} v{version}")
        return definition

    def latest(self, name: str) -> FeatureDefinition | None:
        matching = [d for d in self._definitions.values() if d.name == name]
        return max(matching, key=lambda d: d.created_at) if matching else None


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
        self, fixtures: RecordRepository[Fixture], results: RecordRepository[MatchResult]
    ) -> None:
        definitions = InMemoryFeatureDefinitionRepository()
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
        self, fixtures: RecordRepository[Fixture], results: RecordRepository[MatchResult]
    ) -> None:
        definitions = InMemoryFeatureDefinitionRepository()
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

        assert len(definitions.registrations) == 2  # called twice
        assert len(definitions._definitions) == 1  # but stored once

    def test_an_entity_with_nothing_computable_is_omitted(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
    ) -> None:
        definitions = InMemoryFeatureDefinitionRepository()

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
    ) -> None:
        definitions = InMemoryFeatureDefinitionRepository()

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
    ) -> None:
        definitions = InMemoryFeatureDefinitionRepository()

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

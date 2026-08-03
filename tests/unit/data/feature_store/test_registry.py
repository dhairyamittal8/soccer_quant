"""Tests for soccer_quant.data.feature_store.registry.

`FeatureDefinition` is the thing a model's reproducibility ultimately rests
on — "trained on features_v3" only means something if `v3` cannot quietly
change meaning — so what matters here is that a definition cannot be
constructed in a self-contradictory shape (duplicate or absent feature
names) and that a registered `(name, version)` behaves like `DatasetVersion`
does: immutable once written, loud when redefined with different content.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from soccer_quant.core.exceptions import ImmutabilityError, RecordNotFoundError
from soccer_quant.core.identifiers import EntityType
from soccer_quant.data.feature_store.registry import (
    FeatureDefinition,
    FeatureDefinitionRepository,
    validate_frame_columns,
)

CREATED_AT = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)


def _definition(**overrides: Any) -> FeatureDefinition:
    defaults: dict[str, Any] = {
        "name": "rest_days",
        "version": "v1",
        "description": "Days of rest since each team's previous fixture.",
        "entity_type": EntityType.FIXTURE,
        "feature_names": ("home_rest_days", "away_rest_days"),
        "source_entity_types": (EntityType.FIXTURE,),
        "transformation_version": "1",
        "created_at": CREATED_AT,
    }
    return FeatureDefinition(**{**defaults, **overrides})


class InMemoryFeatureDefinitionRepository:
    def __init__(self) -> None:
        self._definitions: dict[tuple[str, str], FeatureDefinition] = {}

    def register(self, definition: FeatureDefinition) -> None:
        key = (definition.name, definition.version)
        existing = self._definitions.get(key)
        if existing is not None:
            if existing != definition:
                raise ImmutabilityError(
                    f"{definition.name} v{definition.version} is already registered "
                    "with different contents"
                )
            return
        self._definitions[key] = definition

    def get(self, name: str, version: str) -> FeatureDefinition | None:
        return self._definitions.get((name, version))

    def require(self, name: str, version: str) -> FeatureDefinition:
        definition = self.get(name, version)
        if definition is None:
            raise RecordNotFoundError(f"no feature definition {name} v{version}")
        return definition

    def latest(self, name: str) -> FeatureDefinition | None:
        matching = [d for d in self._definitions.values() if d.name == name]
        if not matching:
            return None
        return max(matching, key=lambda d: d.created_at)


class TestFeatureDefinitionValidation:
    def test_a_well_formed_definition_is_constructed(self) -> None:
        definition = _definition()

        assert definition.feature_names == ("home_rest_days", "away_rest_days")

    def test_duplicate_feature_names_are_rejected(self) -> None:
        with pytest.raises(ValidationError, match="duplicate feature names"):
            _definition(feature_names=("rest_days", "rest_days"))

    def test_an_empty_feature_names_tuple_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            _definition(feature_names=())

    def test_an_empty_name_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            _definition(name="")

    def test_an_empty_transformation_version_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            _definition(transformation_version="")


class TestValidateFrameColumns:
    def test_matching_columns_pass(self) -> None:
        validate_frame_columns(_definition(), ["home_rest_days", "away_rest_days"])

    def test_a_missing_column_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="rest_days"):
            validate_frame_columns(_definition(), ["home_rest_days"])

    def test_an_extra_column_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="rest_days"):
            validate_frame_columns(
                _definition(), ["home_rest_days", "away_rest_days", "unexpected"]
            )


class TestFeatureDefinitionRepository:
    def test_register_then_require_round_trips(self) -> None:
        repo: FeatureDefinitionRepository = InMemoryFeatureDefinitionRepository()
        definition = _definition()

        repo.register(definition)

        assert repo.require("rest_days", "v1") == definition

    def test_requiring_an_unregistered_definition_fails_loudly(self) -> None:
        repo = InMemoryFeatureDefinitionRepository()

        with pytest.raises(RecordNotFoundError):
            repo.require("rest_days", "v1")

    def test_get_returns_none_for_an_unregistered_definition(self) -> None:
        repo = InMemoryFeatureDefinitionRepository()

        assert repo.get("rest_days", "v1") is None

    def test_reregistering_identical_content_is_a_no_op(self) -> None:
        repo = InMemoryFeatureDefinitionRepository()
        definition = _definition()
        repo.register(definition)

        repo.register(definition)  # must not raise

        assert repo.require("rest_days", "v1") == definition

    def test_redefining_under_the_same_name_and_version_is_rejected(self) -> None:
        repo = InMemoryFeatureDefinitionRepository()
        repo.register(_definition())

        with pytest.raises(ImmutabilityError):
            repo.register(_definition(description="a different description entirely"))

    def test_latest_returns_the_most_recently_created_version(self) -> None:
        repo = InMemoryFeatureDefinitionRepository()
        older = _definition(version="v1", created_at=CREATED_AT)
        newer = _definition(version="v2", created_at=datetime(2026, 8, 4, 12, 0, tzinfo=UTC))
        repo.register(older)
        repo.register(newer)

        assert repo.latest("rest_days") == newer

    def test_latest_returns_none_when_nothing_is_registered(self) -> None:
        repo = InMemoryFeatureDefinitionRepository()

        assert repo.latest("rest_days") is None

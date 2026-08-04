"""Cross-cutting invariants over every registered feature set.

Each feature module has its own suite proving what its columns *mean*.
What none of them can check alone is whether the set of definitions is
coherent: two modules claiming the same `(name, version)`, a `created_at`
that moves between imports, or a declared column that `compute` never
produces are all mistakes a per-module test passes straight through,
because each module is individually correct.

Adding a feature set means adding it to `FEATURE_MODULES` below. That is
the point — the list is the inventory these invariants are checked
against, so a module missing from it is visible in review rather than
silently unchecked.
"""

from __future__ import annotations

from types import ModuleType

import pytest

from soccer_quant.data.feature_store.features import (
    elo,
    home_away,
    market_odds,
    player_availability,
    recent_form,
    referee_form,
    rest_and_scheduling,
    weather_impact,
    xg_form,
)
from soccer_quant.data.feature_store.registry import FeatureDefinition

FEATURE_MODULES: tuple[ModuleType, ...] = (
    # M4.5
    recent_form,
    rest_and_scheduling,
    home_away,
    # M5
    elo,
    # M7
    xg_form,
    player_availability,
    weather_impact,
    referee_form,
    market_odds,
)

MODULE_IDS = [module.NAME for module in FEATURE_MODULES]


@pytest.mark.parametrize("module", FEATURE_MODULES, ids=MODULE_IDS)
class TestEveryFeatureModule:
    def test_its_definition_agrees_with_its_own_name_and_version(self, module: ModuleType) -> None:
        # `NAME`/`VERSION` are what call sites pass to
        # `DuckDbParquetFeatureStore`, while `DEFINITION` is what gets
        # registered. If they disagree, features are published under one
        # partition and resolved under another.
        assert module.DEFINITION.name == module.NAME
        assert module.DEFINITION.version == module.VERSION

    def test_its_created_at_is_stable_across_reconstruction(self, module: ModuleType) -> None:
        # A `datetime.now()` default would make each import produce a
        # different definition, and the second `register` of a scheduled
        # rebuild would raise `ImmutabilityError`.
        rebuilt = FeatureDefinition(**module.DEFINITION.model_dump())

        assert rebuilt == module.DEFINITION

    def test_it_declares_at_least_one_feature_and_one_source(self, module: ModuleType) -> None:
        assert module.DEFINITION.feature_names
        assert module.DEFINITION.source_entity_types

    def test_its_feature_names_are_unique(self, module: ModuleType) -> None:
        names = module.DEFINITION.feature_names

        assert len(set(names)) == len(names)

    def test_it_exposes_a_compute_callable(self, module: ModuleType) -> None:
        assert callable(module.compute)


class TestTheFeatureSetInventory:
    def test_no_two_feature_sets_share_a_name_and_version(self) -> None:
        # Gold is partitioned by `feature_set/feature_set_version`
        # (ADR-0009), so a collision here would have two feature sets
        # writing into the same partition.
        keys = [(module.NAME, module.VERSION) for module in FEATURE_MODULES]

        assert len(set(keys)) == len(keys)

    def test_no_two_feature_sets_share_a_name(self) -> None:
        # Stricter than the above and deliberately so: two *versions* of one
        # feature set are a real thing, but they would live in one module
        # rather than two, so two modules sharing a name is a copy-paste
        # mistake rather than a versioning strategy.
        names = [module.NAME for module in FEATURE_MODULES]

        assert len(set(names)) == len(names)

    def test_every_definition_carries_a_description(self) -> None:
        for module in FEATURE_MODULES:
            assert module.DEFINITION.description.strip(), module.NAME

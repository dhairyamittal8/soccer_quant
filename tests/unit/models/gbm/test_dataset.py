"""Tests for soccer_quant.models.gbm.dataset.

Four kinds of evidence:

1. Assembly correctness: a team-scoped source's values land under the
   right `home_team_`/`away_team_` prefix, a fixture-scoped source's land
   unprefixed, and a store with nothing computable for an entity produces
   `NaN` across its whole column group rather than a partial row.
2. Schema stability: `feature_names` reflects every source's declared
   columns regardless of which fixtures/teams are actually present --
   proven by asserting it on an empty result too.
3. Point-in-time correctness of the one thing this module looks up itself
   (the label): a result ingested after `as_of`, or with no countable
   result at all, must not produce a label.
4. Efficiency/determinism: a team-scoped store is queried exactly once
   even when the same team appears as both a fixture's home and away side
   across multiple fixtures in one frame.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId, EntityType
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.core.types import MatchStatus
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.models.gbm.dataset import (
    FeatureSource,
    _numeric,
    build_training_frame,
)

AS_OF = datetime(2026, 6, 1, tzinfo=UTC)
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _definition(**overrides: Any) -> FeatureDefinition:
    defaults: dict[str, Any] = {
        "name": "test_feature_set",
        "version": "v1",
        "description": "A feature set for dataset-pipeline tests.",
        "entity_type": EntityType.TEAM,
        "feature_names": ("value",),
        "source_entity_types": (),
        "transformation_version": "1",
        "created_at": T0,
    }
    return FeatureDefinition(**{**defaults, **overrides})


class TestNumericCoercion:
    def test_none_becomes_nan(self) -> None:
        assert math.isnan(_numeric(None, feature_name="x"))

    def test_bool_becomes_one_or_zero_not_true_or_false(self) -> None:
        # bool is an int subclass in Python; this asserts the bool branch
        # actually runs before the int/float branch would (see _numeric's
        # own docstring for why the check order matters).
        assert _numeric(True, feature_name="x") == 1.0
        assert _numeric(False, feature_name="x") == 0.0

    def test_int_and_float_pass_through_as_float(self) -> None:
        assert _numeric(3, feature_name="x") == 3.0
        assert _numeric(2.5, feature_name="x") == 2.5

    def test_a_string_value_raises(self) -> None:
        with pytest.raises(DomainError, match="non-numeric"):
            _numeric("not a number", feature_name="x")


class TestSourceValidation:
    def test_a_fixture_scoped_definition_passed_as_a_team_source_is_rejected(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_feature_store: type,
    ) -> None:
        wrong_source = FeatureSource(
            definition=_definition(entity_type=EntityType.FIXTURE),
            store=make_feature_store("test_feature_set", "v1", {}),
        )

        with pytest.raises(DomainError, match="team"):
            build_training_frame(
                [],
                fixtures=fixtures,
                results=results,
                team_feature_sources=[wrong_source],
                fixture_feature_sources=[],
                as_of=AS_OF,
            )

    def test_a_team_scoped_definition_passed_as_a_fixture_source_is_rejected(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_feature_store: type,
    ) -> None:
        wrong_source = FeatureSource(
            definition=_definition(entity_type=EntityType.TEAM),
            store=make_feature_store("test_feature_set", "v1", {}),
        )

        with pytest.raises(DomainError, match="fixture"):
            build_training_frame(
                [],
                fixtures=fixtures,
                results=results,
                team_feature_sources=[],
                fixture_feature_sources=[wrong_source],
                as_of=AS_OF,
            )


class TestAssembly:
    def test_a_team_scoped_source_lands_under_the_home_and_away_prefixes(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        team_id: Callable[[str], CanonicalId],
        make_feature_store: type,
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])

        form = FeatureSource(
            definition=_definition(name="recent_form", feature_names=("form_points_last5",)),
            store=make_feature_store(
                "recent_form",
                "v1",
                {
                    team_id("Arsenal"): {"form_points_last5": 12.0},
                    team_id("Chelsea"): {"form_points_last5": 6.0},
                },
            ),
        )

        frame = build_training_frame(
            [fixture.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[form],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        assert len(frame.rows) == 1
        row = frame.rows[0]
        assert row.features["home_team_form_points_last5"] == 12.0
        assert row.features["away_team_form_points_last5"] == 6.0

    def test_a_fixture_scoped_source_lands_unprefixed(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_feature_store: type,
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])

        elo = FeatureSource(
            definition=_definition(
                name="elo_ratings", entity_type=EntityType.FIXTURE, feature_names=("elo_diff",)
            ),
            store=make_feature_store(
                "elo_ratings", "v1", {fixture.canonical_id: {"elo_diff": 42.0}}
            ),
        )

        frame = build_training_frame(
            [fixture.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[],
            fixture_feature_sources=[elo],
            as_of=AS_OF,
        )

        assert frame.rows[0].features == {"elo_diff": 42.0}

    def test_a_team_with_nothing_computable_is_nan_across_the_whole_source(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        team_id: Callable[[str], CanonicalId],
        make_feature_store: type,
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])

        xg = FeatureSource(
            definition=_definition(name="xg_form", feature_names=("xg_for_last5", "xg_trend")),
            # Only Arsenal has a row; Chelsea has no history yet.
            store=make_feature_store(
                "xg_form", "v1", {team_id("Arsenal"): {"xg_for_last5": 1.5, "xg_trend": 0.1}}
            ),
        )

        frame = build_training_frame(
            [fixture.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[xg],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        features = frame.rows[0].features
        assert features["home_team_xg_for_last5"] == 1.5
        assert math.isnan(features["away_team_xg_for_last5"])
        assert math.isnan(features["away_team_xg_trend"])

    def test_a_fixture_with_nothing_computable_in_a_fixture_scoped_source_is_nan(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_feature_store: type,
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])

        weather = FeatureSource(
            definition=_definition(
                name="weather_impact",
                entity_type=EntityType.FIXTURE,
                feature_names=("temperature_c",),
            ),
            store=make_feature_store("weather_impact", "v1", {}),  # no observation at all
        )

        frame = build_training_frame(
            [fixture.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[],
            fixture_feature_sources=[weather],
            as_of=AS_OF,
        )

        assert math.isnan(frame.rows[0].features["temperature_c"])

    def test_a_string_feature_value_from_a_source_raises(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        team_id: Callable[[str], CanonicalId],
        make_feature_store: type,
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])

        bad = FeatureSource(
            definition=_definition(feature_names=("value",)),
            store=make_feature_store(
                "test_feature_set", "v1", {team_id("Arsenal"): {"value": "not numeric"}}
            ),
        )

        with pytest.raises(DomainError, match="non-numeric"):
            build_training_frame(
                [fixture.canonical_id],
                fixtures=fixtures,
                results=results,
                team_feature_sources=[bad],
                fixture_feature_sources=[],
                as_of=AS_OF,
            )


class TestUnknownFixtures:
    def test_a_fixture_not_known_as_of_the_cutoff_is_skipped(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
    ) -> None:
        late = make_fixture("Arsenal", "Chelsea", T0, ingested_at=AS_OF + timedelta(days=1))
        fixtures.add_all([late])

        frame = build_training_frame(
            [late.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        assert frame.rows == ()

    def test_an_id_with_no_fixture_record_at_all_is_skipped(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        team_id: Callable[[str], CanonicalId],
    ) -> None:
        bogus_id = team_id("Not A Fixture")  # any well-formed CanonicalId will do

        frame = build_training_frame(
            [bogus_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        assert frame.rows == ()


class TestSchemaStability:
    def test_feature_names_reflects_every_source_regardless_of_what_is_present(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_feature_store: type,
    ) -> None:
        team_source = FeatureSource(
            definition=_definition(name="a", feature_names=("x", "y")),
            store=make_feature_store("a", "v1", {}),
        )
        fixture_source = FeatureSource(
            definition=_definition(name="b", entity_type=EntityType.FIXTURE, feature_names=("z",)),
            store=make_feature_store("b", "v1", {}),
        )

        frame = build_training_frame(
            [],  # no fixtures at all
            fixtures=fixtures,
            results=results,
            team_feature_sources=[team_source],
            fixture_feature_sources=[fixture_source],
            as_of=AS_OF,
        )

        assert frame.rows == ()
        assert frame.feature_names == (
            "home_team_x",
            "home_team_y",
            "away_team_x",
            "away_team_y",
            "z",
        )


class TestLabel:
    def test_a_home_win_labels_home(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 2, 1)])

        frame = build_training_frame(
            [fixture.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        assert frame.rows[0].label is MatchWinnerSelection.HOME

    def test_an_away_win_labels_away(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 0, 1)])

        frame = build_training_frame(
            [fixture.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        assert frame.rows[0].label is MatchWinnerSelection.AWAY

    def test_a_draw_labels_draw(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 1, 1)])

        frame = build_training_frame(
            [fixture.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        assert frame.rows[0].label is MatchWinnerSelection.DRAW

    def test_no_results_repository_means_every_label_is_none(
        self,
        fixtures: RecordRepository[Fixture],
        make_fixture: Callable[..., Fixture],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])

        frame = build_training_frame(
            [fixture.canonical_id],
            fixtures=fixtures,
            results=None,
            team_feature_sources=[],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        assert frame.rows[0].label is None

    def test_a_not_yet_played_fixture_has_no_label(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
    ) -> None:
        # Kickoff is far in the future, but the fixture itself -- a
        # published, not-yet-played match -- is already known as of AS_OF.
        fixture = make_fixture(
            "Arsenal",
            "Chelsea",
            T0 + timedelta(days=365),
            ingested_at=T0,
            status=MatchStatus.SCHEDULED,
        )
        fixtures.add_all([fixture])

        frame = build_training_frame(
            [fixture.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        assert frame.rows[0].label is None

    def test_an_uncountable_result_status_has_no_label(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 0, 0, status=MatchStatus.ABANDONED)])

        frame = build_training_frame(
            [fixture.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        assert frame.rows[0].label is None

    def test_a_result_ingested_after_as_of_does_not_leak_into_the_label(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        # The point-in-time correctness case this module is responsible
        # for itself: a result that exists, and would resolve to HOME, but
        # was not yet known as of the frame's own cutoff.
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 3, 0, ingested_at=AS_OF + timedelta(days=1))])

        frame = build_training_frame(
            [fixture.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        assert frame.rows[0].label is None


class TestStoreQueryEfficiency:
    def test_a_team_scoped_store_is_queried_exactly_once_per_frame(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        team_id: Callable[[str], CanonicalId],
        make_feature_store: type,
    ) -> None:
        # Arsenal appears as the home side once and the away side once
        # across two fixtures -- the store backing a team-scoped source
        # must still be queried once for the frame, not once per side.
        fixture_1 = make_fixture("Arsenal", "Chelsea", T0)
        fixture_2 = make_fixture("Liverpool", "Arsenal", T0 + timedelta(days=7))
        fixtures.add_all([fixture_1, fixture_2])

        store = make_feature_store(
            "recent_form",
            "v1",
            {
                team_id("Arsenal"): {"form_points_last5": 10.0},
                team_id("Chelsea"): {"form_points_last5": 5.0},
                team_id("Liverpool"): {"form_points_last5": 8.0},
            },
        )
        source = FeatureSource(
            definition=_definition(name="recent_form", feature_names=("form_points_last5",)),
            store=store,
        )

        build_training_frame(
            [fixture_1.canonical_id, fixture_2.canonical_id],
            fixtures=fixtures,
            results=results,
            team_feature_sources=[source],
            fixture_feature_sources=[],
            as_of=AS_OF,
        )

        assert len(store.calls) == 1
        assert set(store.calls[0]) == {
            team_id("Arsenal"),
            team_id("Chelsea"),
            team_id("Liverpool"),
        }

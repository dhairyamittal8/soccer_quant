"""Tests for soccer_quant.data.feature_store.features.referee_form.

`compute` must aggregate every known match for a referee (not filtered by
fixture, unlike `weather_impact`), average card/foul fields only over the
matches that actually reported them, respect the point-in-time cutoff, and
return `None` for a referee with no tracked match at all.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from soccer_quant.core.exceptions import ImmutabilityError, RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.data.feature_store.features.build import build_feature_frame
from soccer_quant.data.feature_store.features.referee_form import (
    DEFINITION,
    NAME,
    VERSION,
    compute,
)
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.schemas.observations import RefereeMatchStats
from soccer_quant.data.storage.ports import RecordRepository

T0 = datetime(2026, 1, 1, 15, 0, tzinfo=UTC)
T1 = datetime(2026, 1, 8, 15, 0, tzinfo=UTC)
AS_OF = datetime(2026, 6, 1, tzinfo=UTC)


def _views(
    fixtures: RecordRepository[Fixture],
    referee_stats: RecordRepository[RefereeMatchStats],
    as_of: datetime = AS_OF,
) -> tuple[PointInTimeView[Fixture], PointInTimeView[RefereeMatchStats]]:
    return PointInTimeView(fixtures, as_of), PointInTimeView(referee_stats, as_of)


class TestCompute:
    def test_a_referee_with_no_matches_returns_none(
        self,
        fixtures: RecordRepository[Fixture],
        referee_stats: RecordRepository[RefereeMatchStats],
        referee_id: Callable[[str], CanonicalId],
    ) -> None:
        assert compute(*_views(fixtures, referee_stats), referee_id("Michael Oliver")) is None

    def test_matches_officiated_count(
        self,
        fixtures: RecordRepository[Fixture],
        referee_stats: RecordRepository[RefereeMatchStats],
        make_fixture: Callable[..., Fixture],
        make_referee_match_stats: Callable[..., RefereeMatchStats],
        referee_id: Callable[[str], CanonicalId],
    ) -> None:
        first = make_fixture("Arsenal", "Chelsea", T0)
        second = make_fixture("Liverpool", "Everton", T1)
        fixtures.add_all([first, second])
        referee_stats.add_all(
            [
                make_referee_match_stats(first, "Michael Oliver"),
                make_referee_match_stats(second, "Michael Oliver"),
            ]
        )

        row = compute(*_views(fixtures, referee_stats), referee_id("Michael Oliver"))

        assert row is not None
        assert row["matches_officiated_count"] == 2.0

    def test_card_and_foul_averages(
        self,
        fixtures: RecordRepository[Fixture],
        referee_stats: RecordRepository[RefereeMatchStats],
        make_fixture: Callable[..., Fixture],
        make_referee_match_stats: Callable[..., RefereeMatchStats],
        referee_id: Callable[[str], CanonicalId],
    ) -> None:
        first = make_fixture("Arsenal", "Chelsea", T0)
        second = make_fixture("Liverpool", "Everton", T1)
        fixtures.add_all([first, second])
        referee_stats.add_all(
            [
                make_referee_match_stats(
                    first,
                    "Michael Oliver",
                    home_yellow_cards=2,
                    away_yellow_cards=2,
                    home_red_cards=0,
                    away_red_cards=0,
                    home_fouls=8,
                    away_fouls=10,
                ),
                make_referee_match_stats(
                    second,
                    "Michael Oliver",
                    home_yellow_cards=4,
                    away_yellow_cards=2,
                    home_red_cards=0,
                    away_red_cards=2,
                    home_fouls=12,
                    away_fouls=14,
                ),
            ]
        )

        row = compute(*_views(fixtures, referee_stats), referee_id("Michael Oliver"))

        assert row is not None
        assert row["avg_yellow_cards_per_match"] == 5.0  # (4 + 6) / 2
        assert row["avg_red_cards_per_match"] == 1.0  # (0 + 2) / 2
        assert row["avg_fouls_per_match"] == 22.0  # (18 + 26) / 2

    def test_home_card_bias_is_positive_when_the_home_side_is_carded_more(
        self,
        fixtures: RecordRepository[Fixture],
        referee_stats: RecordRepository[RefereeMatchStats],
        make_fixture: Callable[..., Fixture],
        make_referee_match_stats: Callable[..., RefereeMatchStats],
        referee_id: Callable[[str], CanonicalId],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        referee_stats.add_all(
            [
                make_referee_match_stats(
                    fixture,
                    "Michael Oliver",
                    home_yellow_cards=4,
                    away_yellow_cards=1,
                    home_red_cards=1,
                    away_red_cards=0,
                )
            ]
        )

        row = compute(*_views(fixtures, referee_stats), referee_id("Michael Oliver"))

        assert row is not None
        assert row["home_card_bias"] == 4.0  # (4+1) - (1+0)

    def test_a_match_missing_card_fields_does_not_pull_the_average_to_zero(
        self,
        fixtures: RecordRepository[Fixture],
        referee_stats: RecordRepository[RefereeMatchStats],
        make_fixture: Callable[..., Fixture],
        make_referee_match_stats: Callable[..., RefereeMatchStats],
        referee_id: Callable[[str], CanonicalId],
    ) -> None:
        first = make_fixture("Arsenal", "Chelsea", T0)
        second = make_fixture("Liverpool", "Everton", T1)
        fixtures.add_all([first, second])
        referee_stats.add_all(
            [
                make_referee_match_stats(first, "Michael Oliver"),  # no cards reported
                make_referee_match_stats(
                    second, "Michael Oliver", home_yellow_cards=3, away_yellow_cards=1
                ),
            ]
        )

        row = compute(*_views(fixtures, referee_stats), referee_id("Michael Oliver"))

        assert row is not None
        assert row["matches_officiated_count"] == 2.0
        assert row["avg_yellow_cards_per_match"] == 4.0  # only the second match counts
        assert row["avg_red_cards_per_match"] is None
        assert row["home_card_bias"] is None  # needs all four fields on one match

    def test_a_different_referee_is_not_conflated(
        self,
        fixtures: RecordRepository[Fixture],
        referee_stats: RecordRepository[RefereeMatchStats],
        make_fixture: Callable[..., Fixture],
        make_referee_match_stats: Callable[..., RefereeMatchStats],
        referee_id: Callable[[str], CanonicalId],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        referee_stats.add_all([make_referee_match_stats(fixture, "Michael Oliver")])

        assert compute(*_views(fixtures, referee_stats), referee_id("Anthony Taylor")) is None

    def test_a_match_ingested_after_as_of_is_not_seen(
        self,
        fixtures: RecordRepository[Fixture],
        referee_stats: RecordRepository[RefereeMatchStats],
        make_fixture: Callable[..., Fixture],
        make_referee_match_stats: Callable[..., RefereeMatchStats],
        referee_id: Callable[[str], CanonicalId],
    ) -> None:
        late = datetime(2026, 12, 1, tzinfo=UTC)
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        referee_stats.add_all(
            [make_referee_match_stats(fixture, "Michael Oliver", ingested_at=late)]
        )

        assert (
            compute(*_views(fixtures, referee_stats, AS_OF), referee_id("Michael Oliver")) is None
        )


class _InMemoryFeatureDefinitionRepository:
    """Matches `test_build.py`'s own fake exactly, so this test proves
    `referee_form` composes with the real `FeatureDefinitionRepository`
    contract, not a weaker stand-in."""

    def __init__(self) -> None:
        self._definitions: dict[tuple[str, str], FeatureDefinition] = {}

    def register(self, definition: FeatureDefinition) -> None:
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


class TestBuildFeatureFrameWiring:
    def test_referee_form_reuses_the_shared_fixture_plus_one_other_wiring(
        self,
        fixtures: RecordRepository[Fixture],
        referee_stats: RecordRepository[RefereeMatchStats],
        make_fixture: Callable[..., Fixture],
        make_referee_match_stats: Callable[..., RefereeMatchStats],
        referee_id: Callable[[str], CanonicalId],
    ) -> None:
        # Like player_availability, referee_form needs no new build wiring:
        # it reads no Fixture data at all, so build.build_feature_frame's
        # existing generic is bound with an unused `_fixtures` argument.
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        referee_stats.add_all(
            [make_referee_match_stats(fixture, "Michael Oliver", home_yellow_cards=2)]
        )
        definitions = _InMemoryFeatureDefinitionRepository()
        oliver_id = referee_id("Michael Oliver")

        frame = build_feature_frame(
            DEFINITION,
            compute,
            fixtures=fixtures,
            results=referee_stats,
            definitions=definitions,
            entity_ids=[oliver_id],
            as_of=AS_OF,
        )

        assert frame.feature_set == NAME
        assert frame.feature_set_version == VERSION
        assert definitions.require(NAME, VERSION) == DEFINITION
        row = frame.get(oliver_id)
        assert row is not None
        assert row.values["matches_officiated_count"] == 1.0

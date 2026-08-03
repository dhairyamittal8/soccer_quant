"""Tests for soccer_quant.data.feature_store.features.elo."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.data.feature_store.features import elo
from soccer_quant.data.feature_store.ports import FeatureValue, PointInTimeView
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.schemas.observations import TeamRating
from soccer_quant.data.storage.ports import RecordRepository

KICKOFF = datetime(2026, 1, 10, 15, 0, tzinfo=UTC)
AS_OF = datetime(2026, 6, 1, tzinfo=UTC)


def _compute(
    fixtures: RecordRepository[Fixture],
    ratings: RecordRepository[TeamRating],
    fixture_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    return elo.compute(
        PointInTimeView(fixtures, AS_OF), PointInTimeView(ratings, AS_OF), fixture_id
    )


class TestCompute:
    def test_an_unknown_fixture_returns_none(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
    ) -> None:
        assert _compute(fixtures, ratings, CanonicalId("nonexistent")) is None

    def test_neither_side_rated_returns_none(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", KICKOFF)
        fixtures.add_all([fixture])

        assert _compute(fixtures, ratings, fixture.canonical_id) is None

    def test_both_sides_rated_produces_home_away_and_diff(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
        make_rating: Callable[..., TeamRating],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", KICKOFF)
        fixtures.add_all([fixture])
        ratings.add_all(
            [
                make_rating("Arsenal", date(2026, 1, 5), 1900.0),
                make_rating("Chelsea", date(2026, 1, 5), 1800.0),
            ]
        )

        value = _compute(fixtures, ratings, fixture.canonical_id)

        assert value is not None
        assert value["home_elo"] == 1900.0
        assert value["away_elo"] == 1800.0
        assert value["elo_diff"] == 100.0

    def test_only_the_home_side_rated_leaves_away_and_diff_none(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
        make_rating: Callable[..., TeamRating],
    ) -> None:
        # A newly promoted away side with no rating history yet.
        fixture = make_fixture("Arsenal", "Chelsea", KICKOFF)
        fixtures.add_all([fixture])
        ratings.add_all([make_rating("Arsenal", date(2026, 1, 5), 1900.0)])

        value = _compute(fixtures, ratings, fixture.canonical_id)

        assert value is not None
        assert value["home_elo"] == 1900.0
        assert value["away_elo"] is None
        assert value["elo_diff"] is None
        assert value["away_elo_trend_5"] is None

    def test_the_latest_rating_strictly_before_kickoff_date_is_used(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
        make_rating: Callable[..., TeamRating],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", KICKOFF)
        fixtures.add_all([fixture])
        ratings.add_all(
            [
                make_rating("Arsenal", date(2025, 12, 1), 1850.0),
                make_rating("Arsenal", KICKOFF.date() - timedelta(days=1), 1900.0),
            ]
        )

        value = _compute(fixtures, ratings, fixture.canonical_id)

        assert value is not None
        assert value["home_elo"] == 1900.0  # the most recent pre-match rating

    def test_a_rating_effective_on_the_kickoff_date_itself_is_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
        make_rating: Callable[..., TeamRating],
    ) -> None:
        # A same-day rating could have been computed from this match's own
        # result -- excluding it is what makes this feature genuinely
        # pre-match rather than merely "known by as_of".
        fixture = make_fixture("Arsenal", "Chelsea", KICKOFF)
        fixtures.add_all([fixture])
        ratings.add_all(
            [
                make_rating("Arsenal", date(2025, 12, 1), 1850.0),
                make_rating("Arsenal", KICKOFF.date(), 2000.0),
            ]
        )

        value = _compute(fixtures, ratings, fixture.canonical_id)

        assert value is not None
        assert value["home_elo"] == 1850.0

    def test_a_rating_effective_after_kickoff_is_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
        make_rating: Callable[..., TeamRating],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", KICKOFF)
        fixtures.add_all([fixture])
        ratings.add_all(
            [
                make_rating("Arsenal", date(2025, 12, 1), 1850.0),
                make_rating("Arsenal", KICKOFF.date() + timedelta(days=7), 2100.0),
            ]
        )

        value = _compute(fixtures, ratings, fixture.canonical_id)

        assert value is not None
        assert value["home_elo"] == 1850.0

    def test_trend_5_is_none_with_five_or_fewer_periods_of_history(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
        make_rating: Callable[..., TeamRating],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", KICKOFF)
        fixtures.add_all([fixture])
        ratings.add_all(
            [
                make_rating("Arsenal", date(2025, 12, 1) + timedelta(weeks=i), 1800.0 + i)
                for i in range(5)
            ]
        )

        value = _compute(fixtures, ratings, fixture.canonical_id)

        assert value is not None
        assert value["home_elo_trend_5"] is None

    def test_trend_5_is_the_change_over_the_last_five_rating_periods(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
        make_rating: Callable[..., TeamRating],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", KICKOFF)
        fixtures.add_all([fixture])
        # 6 periods: ratings 1800, 1810, ..., 1850. The 5-period trend
        # compares the latest (index -1, 1850) against index -6 (1800).
        ratings.add_all(
            [
                make_rating("Arsenal", date(2025, 12, 1) + timedelta(weeks=i), 1800.0 + i * 10)
                for i in range(6)
            ]
        )

        value = _compute(fixtures, ratings, fixture.canonical_id)

        assert value is not None
        assert value["home_elo_trend_5"] == 50.0  # 1850 - 1800

    def test_a_fact_ingested_after_as_of_does_not_affect_the_result(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
        make_rating: Callable[..., TeamRating],
    ) -> None:
        late = datetime(2026, 12, 1, tzinfo=UTC)
        fixture = make_fixture("Arsenal", "Chelsea", KICKOFF, ingested_at=KICKOFF)
        fixtures.add_all([fixture])
        ratings.add_all([make_rating("Arsenal", date(2025, 12, 1), 1900.0, ingested_at=late)])

        assert _compute(fixtures, ratings, fixture.canonical_id) is None

    def test_the_fixture_itself_is_point_in_time_correct(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
        make_rating: Callable[..., TeamRating],
    ) -> None:
        late = datetime(2026, 12, 1, tzinfo=UTC)
        fixture = make_fixture("Arsenal", "Chelsea", KICKOFF, ingested_at=late)
        fixtures.add_all([fixture])
        ratings.add_all([make_rating("Arsenal", date(2025, 12, 1), 1900.0)])

        assert _compute(fixtures, ratings, fixture.canonical_id) is None


class TestDefinition:
    def test_the_declared_feature_names_match_what_compute_produces(
        self,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
        make_rating: Callable[..., TeamRating],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", KICKOFF)
        fixtures.add_all([fixture])
        ratings.add_all([make_rating("Arsenal", date(2025, 12, 1), 1900.0)])

        value = _compute(fixtures, ratings, fixture.canonical_id)

        assert value is not None
        assert set(value.keys()) == set(elo.DEFINITION.feature_names)

    def test_the_entity_type_is_fixture_not_team(self) -> None:
        # Unlike recent_form/rest_and_scheduling/home_away, which are all
        # team-scoped, elo needs both sides at once to express elo_diff.
        from soccer_quant.core.identifiers import EntityType

        assert elo.DEFINITION.entity_type is EntityType.FIXTURE

    def test_created_at_is_a_fixed_value_not_the_wall_clock(self) -> None:
        rebuilt = elo.DEFINITION.model_copy()

        assert rebuilt == elo.DEFINITION
        assert rebuilt.created_at == elo._DEFINED_AT

"""Tests for soccer_quant.data.feature_store.features.rest_and_scheduling."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.data.feature_store.features import rest_and_scheduling
from soccer_quant.data.feature_store.ports import FeatureValue, PointInTimeView
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.storage.ports import RecordRepository

BASE = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
AS_OF = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

VENUE_A = derive_canonical_id(EntityType.VENUE, "Stadium A")
VENUE_B = derive_canonical_id(EntityType.VENUE, "Stadium B")


def _compute(
    fixtures: RecordRepository[Fixture],
    results: RecordRepository[MatchResult],
    team_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    return rest_and_scheduling.compute(
        PointInTimeView(fixtures, AS_OF), PointInTimeView(results, AS_OF), team_id
    )


class TestCompute:
    def test_no_history_returns_none(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
    ) -> None:
        assert _compute(fixtures, results, arsenal) is None

    def test_days_since_previous_match_is_measured_from_as_of(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        kickoff = AS_OF - timedelta(days=6)
        fixture = make_fixture("Arsenal", "Chelsea", kickoff)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 1, 0)])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["days_since_previous_match"] == 6.0

    def test_fixture_congestion_counts_only_matches_in_the_trailing_14_days(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        inside = [
            make_fixture("Arsenal", "Chelsea", AS_OF - timedelta(days=3)),
            make_fixture("Arsenal", "Liverpool", AS_OF - timedelta(days=10)),
        ]
        outside = make_fixture("Arsenal", "Everton", AS_OF - timedelta(days=20))
        fixtures.add_all([*inside, outside])
        results.add_all([make_result(f, 1, 0) for f in [*inside, outside]])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["fixture_congestion_14d"] == 2.0

    def test_a_consecutive_home_run_is_a_positive_streak(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        matches = [
            make_fixture("Arsenal", "Chelsea", BASE),
            make_fixture("Arsenal", "Liverpool", BASE + timedelta(weeks=1)),
            make_fixture("Arsenal", "Everton", BASE + timedelta(weeks=2)),
        ]
        fixtures.add_all(matches)
        results.add_all([make_result(m, 1, 0) for m in matches])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["home_away_streak"] == 3.0

    def test_a_consecutive_away_run_is_a_negative_streak(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        matches = [
            make_fixture("Chelsea", "Arsenal", BASE),
            make_fixture("Liverpool", "Arsenal", BASE + timedelta(weeks=1)),
        ]
        fixtures.add_all(matches)
        results.add_all([make_result(m, 1, 0) for m in matches])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["home_away_streak"] == -2.0

    def test_the_streak_stops_at_the_first_venue_type_change(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        matches = [
            make_fixture("Arsenal", "Chelsea", BASE),  # home, breaks the streak
            make_fixture("Liverpool", "Arsenal", BASE + timedelta(weeks=1)),  # away
            make_fixture("Everton", "Arsenal", BASE + timedelta(weeks=2)),  # away
        ]
        fixtures.add_all(matches)
        results.add_all([make_result(m, 1, 0) for m in matches])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["home_away_streak"] == -2.0

    def test_travel_flag_is_none_with_fewer_than_two_matches(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", BASE, venue_id=VENUE_A)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 1, 0)])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["travel_flag"] is None

    def test_travel_flag_is_none_when_venue_data_is_missing(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        matches = [
            make_fixture("Arsenal", "Chelsea", BASE, venue_id=None),
            make_fixture("Arsenal", "Liverpool", BASE + timedelta(weeks=1), venue_id=VENUE_A),
        ]
        fixtures.add_all(matches)
        results.add_all([make_result(m, 1, 0) for m in matches])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["travel_flag"] is None

    def test_travel_flag_is_true_when_the_venue_changed(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        matches = [
            make_fixture("Arsenal", "Chelsea", BASE, venue_id=VENUE_A),
            make_fixture("Arsenal", "Liverpool", BASE + timedelta(weeks=1), venue_id=VENUE_B),
        ]
        fixtures.add_all(matches)
        results.add_all([make_result(m, 1, 0) for m in matches])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["travel_flag"] == 1.0

    def test_travel_flag_is_false_when_the_venue_is_unchanged(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        matches = [
            make_fixture("Arsenal", "Chelsea", BASE, venue_id=VENUE_A),
            make_fixture("Arsenal", "Liverpool", BASE + timedelta(weeks=1), venue_id=VENUE_A),
        ]
        fixtures.add_all(matches)
        results.add_all([make_result(m, 1, 0) for m in matches])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["travel_flag"] == 0.0

    def test_a_fact_ingested_after_as_of_does_not_affect_the_result(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        late = datetime(2026, 12, 1, tzinfo=UTC)
        fixture = make_fixture("Arsenal", "Chelsea", BASE, ingested_at=late)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 5, 0, ingested_at=late)])

        assert _compute(fixtures, results, arsenal) is None


class TestDefinition:
    def test_the_declared_feature_names_match_what_compute_produces(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 1, 0)])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert set(value.keys()) == set(rest_and_scheduling.DEFINITION.feature_names)

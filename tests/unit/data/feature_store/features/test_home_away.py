"""Tests for soccer_quant.data.feature_store.features.home_away."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.data.feature_store.features import home_away
from soccer_quant.data.feature_store.ports import FeatureValue, PointInTimeView
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.storage.ports import RecordRepository

BASE = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
AS_OF = datetime(2026, 6, 1, tzinfo=UTC)


def _compute(
    fixtures: RecordRepository[Fixture],
    results: RecordRepository[MatchResult],
    team_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    return home_away.compute(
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

    def test_home_only_history_leaves_away_features_none(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 2, 0)])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["home_ppg"] == 3.0
        assert value["home_goals_for_avg"] == 2.0
        assert value["away_ppg"] is None
        assert value["away_goals_for_avg"] is None
        assert value["home_advantage_ppg"] is None
        assert value["home_advantage_goals_for"] is None

    def test_away_only_history_leaves_home_features_none(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Chelsea", "Arsenal", BASE)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 0, 1)])

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["away_ppg"] == 3.0
        assert value["away_goals_for_avg"] == 1.0
        assert value["home_ppg"] is None
        assert value["home_goals_for_avg"] is None
        assert value["home_advantage_ppg"] is None
        assert value["home_advantage_goals_for"] is None

    def test_home_ppg_and_away_ppg_average_independently_over_each_side(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        # Home: win, draw -> (3 + 1) / 2 = 2.0 ppg.
        # Away: loss, loss -> 0.0 ppg.
        home_matches = [
            make_fixture("Arsenal", "Chelsea", BASE, ingested_at=BASE),
            make_fixture("Arsenal", "Liverpool", BASE + timedelta(weeks=1)),
        ]
        away_matches = [
            make_fixture("Everton", "Arsenal", BASE + timedelta(weeks=2)),
            make_fixture("Fulham", "Arsenal", BASE + timedelta(weeks=3)),
        ]
        fixtures.add_all([*home_matches, *away_matches])
        results.add_all(
            [
                make_result(home_matches[0], 2, 0),  # win
                make_result(home_matches[1], 1, 1),  # draw
                make_result(away_matches[0], 3, 0),  # Arsenal lose 0-3
                make_result(away_matches[1], 2, 0),  # Arsenal lose 0-2
            ]
        )

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["home_ppg"] == 2.0
        assert value["away_ppg"] == 0.0

    def test_home_goals_for_avg_only_counts_goals_scored_at_home(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        home_matches = [
            make_fixture("Arsenal", "Chelsea", BASE),
            make_fixture("Arsenal", "Liverpool", BASE + timedelta(weeks=1)),
        ]
        away_match = make_fixture("Everton", "Arsenal", BASE + timedelta(weeks=2))
        fixtures.add_all([*home_matches, away_match])
        results.add_all(
            [
                make_result(home_matches[0], 3, 1),
                make_result(home_matches[1], 1, 1),
                make_result(away_match, 0, 5),  # Arsenal (away) scored 5
            ]
        )

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["home_goals_for_avg"] == 2.0  # (3 + 1) / 2
        assert value["away_goals_for_avg"] == 5.0

    def test_home_advantage_is_home_minus_away(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        home_match = make_fixture("Arsenal", "Chelsea", BASE)
        away_match = make_fixture("Liverpool", "Arsenal", BASE + timedelta(weeks=1))
        fixtures.add_all([home_match, away_match])
        results.add_all(
            [
                make_result(home_match, 3, 0),  # home win, 3 pts, 3 goals
                make_result(away_match, 1, 0),  # away loss, 0 pts, 0 goals for Arsenal
            ]
        )

        value = _compute(fixtures, results, arsenal)

        assert value is not None
        assert value["home_advantage_ppg"] == 3.0  # 3.0 - 0.0
        assert value["home_advantage_goals_for"] == 3.0  # 3.0 - 0.0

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
        assert set(value.keys()) == set(home_away.DEFINITION.feature_names)

    def test_created_at_is_a_fixed_value_not_the_wall_clock(self) -> None:
        # Guards against `created_at` drifting to `datetime.now()`, which
        # would break idempotent registration (see the module's own note):
        # two `FeatureDefinition`s built moments apart must be equal.
        rebuilt = home_away.DEFINITION.model_copy()

        assert rebuilt == home_away.DEFINITION
        assert rebuilt.created_at == home_away._DEFINED_AT

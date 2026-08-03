"""Tests for soccer_quant.data.feature_store.features.recent_form."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.data.feature_store.features import recent_form
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.storage.ports import RecordRepository

BASE = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
AS_OF = datetime(2026, 6, 1, tzinfo=UTC)


def _play_matches(
    fixtures: RecordRepository[Fixture],
    results: RecordRepository[MatchResult],
    make_fixture: Callable[..., Fixture],
    make_result: Callable[..., MatchResult],
    scorelines: list[tuple[int, int]],
    *,
    home: str = "Arsenal",
    away: str = "Chelsea",
) -> None:
    """Play `len(scorelines)` matches for `home` against `away`, one week apart."""
    for i, (home_goals, away_goals) in enumerate(scorelines):
        fixture = make_fixture(home, away, BASE + timedelta(weeks=i))
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, home_goals, away_goals)])


class TestCompute:
    def test_no_history_returns_none(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
    ) -> None:
        value = recent_form.compute(
            PointInTimeView(fixtures, AS_OF), PointInTimeView(results, AS_OF), arsenal
        )

        assert value is None

    def test_a_single_win_is_reflected_in_every_feature(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        _play_matches(fixtures, results, make_fixture, make_result, [(2, 0)])

        value = recent_form.compute(
            PointInTimeView(fixtures, AS_OF), PointInTimeView(results, AS_OF), arsenal
        )

        assert value == {
            "form_points_last5": 3.0,
            "form_points_last10": 3.0,
            "points_per_match_last10": 3.0,
            "goals_for_last10": 2.0,
            "goals_against_last10": 0.0,
            "goal_difference_last10": 2.0,
        }

    def test_form_last5_only_counts_the_five_most_recent_matches(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        # 3 losses (0 pts) then 5 wins (3 pts each) = 8 matches total.
        _play_matches(
            fixtures,
            results,
            make_fixture,
            make_result,
            [(0, 1), (0, 1), (0, 1), (1, 0), (1, 0), (1, 0), (1, 0), (1, 0)],
        )

        value = recent_form.compute(
            PointInTimeView(fixtures, AS_OF), PointInTimeView(results, AS_OF), arsenal
        )

        assert value is not None
        assert value["form_points_last5"] == 15.0  # only the 5 most recent wins
        assert value["form_points_last10"] == 15.0  # all 8 matches, 5 wins + 3 losses

    def test_last10_window_excludes_matches_older_than_ten(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        # 1 old loss, then 10 wins = 11 matches; the loss must not count.
        _play_matches(fixtures, results, make_fixture, make_result, [(0, 1)] + [(1, 0)] * 10)

        value = recent_form.compute(
            PointInTimeView(fixtures, AS_OF), PointInTimeView(results, AS_OF), arsenal
        )

        assert value is not None
        assert value["form_points_last10"] == 30.0
        assert value["points_per_match_last10"] == 3.0
        assert value["goals_against_last10"] == 0.0

    def test_a_draw_scores_one_point_and_equal_goals(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        _play_matches(fixtures, results, make_fixture, make_result, [(1, 1)])

        value = recent_form.compute(
            PointInTimeView(fixtures, AS_OF), PointInTimeView(results, AS_OF), arsenal
        )

        assert value is not None
        assert value["form_points_last5"] == 1.0
        assert value["goal_difference_last10"] == 0.0

    def test_an_away_teams_goals_are_correctly_oriented(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        chelsea: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        # Arsenal (home) 1, Chelsea (away) 3 — a Chelsea win.
        _play_matches(fixtures, results, make_fixture, make_result, [(1, 3)])

        value = recent_form.compute(
            PointInTimeView(fixtures, AS_OF), PointInTimeView(results, AS_OF), chelsea
        )

        assert value is not None
        assert value["form_points_last5"] == 3.0
        assert value["goals_for_last10"] == 3.0
        assert value["goals_against_last10"] == 1.0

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

        value = recent_form.compute(
            PointInTimeView(fixtures, AS_OF), PointInTimeView(results, AS_OF), arsenal
        )

        assert value is None


class TestDefinition:
    def test_the_declared_feature_names_match_what_compute_produces(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        _play_matches(fixtures, results, make_fixture, make_result, [(1, 0)])

        value = recent_form.compute(
            PointInTimeView(fixtures, AS_OF), PointInTimeView(results, AS_OF), arsenal
        )

        assert value is not None
        assert set(value.keys()) == set(recent_form.DEFINITION.feature_names)

    def test_created_at_is_a_fixed_value_not_the_wall_clock(self) -> None:
        # Guards against `created_at` drifting to `datetime.now()`, which
        # would break idempotent registration (see the module's own note):
        # two `FeatureDefinition`s built moments apart must be equal.
        rebuilt = recent_form.DEFINITION.model_copy()

        assert rebuilt == recent_form.DEFINITION
        assert rebuilt.created_at == recent_form._DEFINED_AT

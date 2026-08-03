"""Tests for soccer_quant.data.feature_store.features.xg_form.

`team_xg_history`'s join is the risky part: it must orient goals correctly
for both home and away rows, respect the point-in-time cutoff on *both*
`MatchTeamStats` and `MatchResult` independently (this feature set is the
first to read two secondary Silver types at once), and skip a row with no
countable result or no xG. `compute` is then checked feature by feature
against hand-computed values, including the windowing and division-guard
edge cases. `build_feature_frame` gets the same wiring-contract tests
`test_build.py` runs against the shared `build.build_feature_frame`, since
this module deliberately does not use that shared function (see the module
docstring) and so needs its own proof it behaves the same way.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from soccer_quant.core.exceptions import ImmutabilityError, RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.types import MatchStatus
from soccer_quant.data.feature_store.features.xg_form import (
    DEFINITION,
    NAME,
    VERSION,
    _average,
    build_feature_frame,
    compute,
    team_xg_history,
)
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.observations import MatchTeamStats
from soccer_quant.data.storage.ports import RecordRepository

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
AS_OF = datetime(2026, 6, 1, tzinfo=UTC)


def _views(
    stats: RecordRepository[MatchTeamStats],
    results: RecordRepository[MatchResult],
    as_of: datetime = AS_OF,
) -> tuple[PointInTimeView[MatchTeamStats], PointInTimeView[MatchResult]]:
    return PointInTimeView(stats, as_of), PointInTimeView(results, as_of)


def _add_match(
    fixtures: RecordRepository[Fixture],
    results: RecordRepository[MatchResult],
    stats: RecordRepository[MatchTeamStats],
    make_fixture: Callable[..., Fixture],
    make_result: Callable[..., MatchResult],
    make_match_team_stats: Callable[..., MatchTeamStats],
    *,
    home: str = "Arsenal",
    away: str = "Chelsea",
    kickoff: datetime,
    home_goals: int,
    away_goals: int,
    team: str,
    is_home: bool,
    expected_goals: float,
    expected_goals_against: float,
    ingested_at: datetime | None = None,
) -> Fixture:
    fixture = make_fixture(home, away, kickoff, ingested_at=ingested_at)
    fixtures.add_all([fixture])
    results.add_all([make_result(fixture, home_goals, away_goals, ingested_at=ingested_at)])
    stats.add_all(
        [
            make_match_team_stats(
                fixture,
                team,
                is_home=is_home,
                expected_goals=expected_goals,
                expected_goals_against=expected_goals_against,
                ingested_at=ingested_at,
            )
        ]
    )
    return fixture


class TestTeamXgHistory:
    def test_a_home_row_is_oriented_correctly(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        _add_match(
            fixtures,
            results,
            stats,
            make_fixture,
            make_result,
            make_match_team_stats,
            kickoff=T0,
            home_goals=2,
            away_goals=1,
            team="Arsenal",
            is_home=True,
            expected_goals=1.5,
            expected_goals_against=0.8,
        )

        history = team_xg_history(*_views(stats, results), arsenal)

        assert len(history) == 1
        match = history[0]
        assert match.goals_for == 2
        assert match.goals_against == 1
        assert match.expected_goals_for == 1.5
        assert match.expected_goals_against == 0.8

    def test_an_away_row_is_oriented_correctly(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        chelsea: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        _add_match(
            fixtures,
            results,
            stats,
            make_fixture,
            make_result,
            make_match_team_stats,
            kickoff=T0,
            home_goals=2,
            away_goals=1,
            team="Chelsea",
            is_home=False,
            expected_goals=0.9,
            expected_goals_against=1.6,
        )

        history = team_xg_history(*_views(stats, results), chelsea)

        assert len(history) == 1
        match = history[0]
        assert match.goals_for == 1
        assert match.goals_against == 2
        assert match.expected_goals_for == 0.9
        assert match.expected_goals_against == 1.6

    def test_a_stats_row_for_a_different_team_is_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        chelsea: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        _add_match(
            fixtures,
            results,
            stats,
            make_fixture,
            make_result,
            make_match_team_stats,
            kickoff=T0,
            home_goals=2,
            away_goals=1,
            team="Arsenal",
            is_home=True,
            expected_goals=1.5,
            expected_goals_against=0.8,
        )

        assert team_xg_history(*_views(stats, results), chelsea) == []

    def test_a_row_with_no_matching_result_is_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0, status=MatchStatus.SCHEDULED)
        fixtures.add_all([fixture])
        stats.add_all(
            [
                make_match_team_stats(
                    fixture,
                    "Arsenal",
                    is_home=True,
                    expected_goals=1.5,
                    expected_goals_against=0.8,
                )
            ]
        )

        assert team_xg_history(*_views(stats, results), arsenal) == []

    def test_a_row_with_an_uncountable_result_is_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0, status=MatchStatus.ABANDONED)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 1, 0, status=MatchStatus.ABANDONED)])
        stats.add_all(
            [
                make_match_team_stats(
                    fixture,
                    "Arsenal",
                    is_home=True,
                    expected_goals=1.5,
                    expected_goals_against=0.8,
                )
            ]
        )

        assert team_xg_history(*_views(stats, results), arsenal) == []

    def test_a_row_with_no_expected_goals_is_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 2, 1)])
        stats.add_all(
            [
                MatchTeamStats(
                    fixture_id=fixture.canonical_id,
                    team_id=arsenal,
                    kickoff_utc=T0,
                    is_home=True,
                    expected_goals=None,
                    expected_goals_against=0.8,
                    ingested_at=T0,
                    sources=fixture.sources,
                )
            ]
        )

        assert team_xg_history(*_views(stats, results), arsenal) == []

    def test_matches_are_returned_oldest_first(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        newer = T0 + timedelta(weeks=1)
        _add_match(
            fixtures,
            results,
            stats,
            make_fixture,
            make_result,
            make_match_team_stats,
            kickoff=newer,
            home_goals=1,
            away_goals=0,
            team="Arsenal",
            is_home=True,
            expected_goals=1.0,
            expected_goals_against=1.0,
        )
        _add_match(
            fixtures,
            results,
            stats,
            make_fixture,
            make_result,
            make_match_team_stats,
            home="Liverpool",
            kickoff=T0,
            home_goals=1,
            away_goals=0,
            team="Arsenal",
            is_home=True,
            expected_goals=2.0,
            expected_goals_against=2.0,
        )

        history = team_xg_history(*_views(stats, results), arsenal)

        assert [match.kickoff_utc for match in history] == [T0, newer]

    def test_a_stats_row_ingested_after_as_of_is_not_seen(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        late = datetime(2026, 12, 1, tzinfo=UTC)
        _add_match(
            fixtures,
            results,
            stats,
            make_fixture,
            make_result,
            make_match_team_stats,
            kickoff=T0,
            home_goals=2,
            away_goals=0,
            team="Arsenal",
            is_home=True,
            expected_goals=1.5,
            expected_goals_against=0.5,
            ingested_at=late,
        )

        assert team_xg_history(*_views(stats, results, AS_OF), arsenal) == []

    def test_a_result_ingested_after_as_of_is_not_seen(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        # The xG row itself is known in time, but the result it depends on
        # is not -- the join must not treat that as a countable match.
        late = datetime(2026, 12, 1, tzinfo=UTC)
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 2, 0, ingested_at=late)])
        stats.add_all(
            [
                make_match_team_stats(
                    fixture,
                    "Arsenal",
                    is_home=True,
                    expected_goals=1.5,
                    expected_goals_against=0.5,
                )
            ]
        )

        assert team_xg_history(*_views(stats, results, AS_OF), arsenal) == []


class TestAverage:
    def test_an_empty_sequence_has_no_average(self) -> None:
        assert _average([], lambda match: match.expected_goals_for) is None


class TestCompute:
    def test_no_history_returns_none(
        self,
        stats: RecordRepository[MatchTeamStats],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
    ) -> None:
        assert compute(*_views(stats, results), arsenal) is None

    def test_rolling_windows_average_all_available_matches_under_five(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        for i, (xg, xga) in enumerate([(1.0, 0.5), (2.0, 1.0), (3.0, 1.5)]):
            _add_match(
                fixtures,
                results,
                stats,
                make_fixture,
                make_result,
                make_match_team_stats,
                home=f"Team{i}",
                kickoff=T0 + timedelta(weeks=i),
                home_goals=1,
                away_goals=0,
                team="Arsenal",
                is_home=False,
                expected_goals=xg,
                expected_goals_against=xga,
            )

        row = compute(*_views(stats, results), arsenal)

        assert row is not None
        assert row["xg_for_last5"] == pytest.approx(2.0)  # mean(1,2,3)
        assert row["xga_last5"] == pytest.approx(1.0)  # mean(0.5,1.0,1.5)
        assert row["xg_for_last10"] == row["xg_for_last5"]

    def test_last10_window_excludes_matches_older_than_ten(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        # An old outlier (xG=10.0), then ten matches of xG=1.0. Both the
        # 5- and 10-match windows must exclude the outlier.
        xg_values = [10.0, *([1.0] * 10)]
        for i, xg in enumerate(xg_values):
            _add_match(
                fixtures,
                results,
                stats,
                make_fixture,
                make_result,
                make_match_team_stats,
                home=f"Team{i}",
                kickoff=T0 + timedelta(weeks=i),
                home_goals=1,
                away_goals=0,
                team="Arsenal",
                is_home=False,
                expected_goals=xg,
                expected_goals_against=1.0,
            )

        row = compute(*_views(stats, results), arsenal)

        assert row is not None
        assert row["xg_for_last5"] == pytest.approx(1.0)
        assert row["xg_for_last10"] == pytest.approx(1.0)

    def test_efficiency_and_difference_features(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        # Ten matches: constant xG_for=2.0 (actual goals_for=3), constant
        # xGA=1.0 (actual goals_against=1).
        for i in range(10):
            _add_match(
                fixtures,
                results,
                stats,
                make_fixture,
                make_result,
                make_match_team_stats,
                home=f"Team{i}",
                kickoff=T0 + timedelta(weeks=i),
                home_goals=3,
                away_goals=1,
                team="Arsenal",
                is_home=True,
                expected_goals=2.0,
                expected_goals_against=1.0,
            )

        row = compute(*_views(stats, results), arsenal)

        assert row is not None
        assert row["goals_minus_xg_last10"] == pytest.approx(1.0)  # 3 - 2
        assert row["goals_against_minus_xga_last10"] == pytest.approx(0.0)  # 1 - 1
        assert row["finishing_efficiency_last10"] == pytest.approx(1.5)  # 3 / 2
        assert row["defensive_efficiency_last10"] == pytest.approx(1.0)  # 1 / 1
        assert row["xg_difference_last5"] == pytest.approx(1.0)  # 2.0 - 1.0
        assert row["xg_difference_last10"] == pytest.approx(1.0)

    def test_finishing_efficiency_is_none_when_xg_for_is_zero(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        _add_match(
            fixtures,
            results,
            stats,
            make_fixture,
            make_result,
            make_match_team_stats,
            kickoff=T0,
            home_goals=0,
            away_goals=1,
            team="Arsenal",
            is_home=False,
            expected_goals=0.0,
            expected_goals_against=0.3,
        )

        row = compute(*_views(stats, results), arsenal)

        assert row is not None
        assert row["finishing_efficiency_last10"] is None

    def test_trend_is_none_with_fewer_than_ten_matches(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        for i in range(9):
            _add_match(
                fixtures,
                results,
                stats,
                make_fixture,
                make_result,
                make_match_team_stats,
                home=f"Team{i}",
                kickoff=T0 + timedelta(weeks=i),
                home_goals=1,
                away_goals=0,
                team="Arsenal",
                is_home=False,
                expected_goals=1.0,
                expected_goals_against=1.0,
            )

        row = compute(*_views(stats, results), arsenal)

        assert row is not None
        assert row["xg_trend"] is None
        assert row["xga_trend"] is None

    def test_trend_compares_the_two_most_recent_five_match_windows(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        # First five matches xG=1.0, next five xG=3.0: trend = 3.0 - 1.0 = 2.0.
        xg_values = [1.0] * 5 + [3.0] * 5
        for i, xg in enumerate(xg_values):
            _add_match(
                fixtures,
                results,
                stats,
                make_fixture,
                make_result,
                make_match_team_stats,
                home=f"Team{i}",
                kickoff=T0 + timedelta(weeks=i),
                home_goals=1,
                away_goals=0,
                team="Arsenal",
                is_home=False,
                expected_goals=xg,
                expected_goals_against=1.0,
            )

        row = compute(*_views(stats, results), arsenal)

        assert row is not None
        assert row["xg_trend"] == pytest.approx(2.0)
        assert row["xga_trend"] == pytest.approx(0.0)  # xGA constant throughout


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


class TestBuildFeatureFrame:
    def test_the_definition_is_registered(
        self, stats: RecordRepository[MatchTeamStats], results: RecordRepository[MatchResult]
    ) -> None:
        definitions = InMemoryFeatureDefinitionRepository()

        build_feature_frame(
            stats=stats,
            results=results,
            definitions=definitions,
            entity_ids=[],
            as_of=AS_OF,
        )

        assert definitions.require(NAME, VERSION) == DEFINITION

    def test_registering_the_same_definition_twice_is_a_no_op(
        self, stats: RecordRepository[MatchTeamStats], results: RecordRepository[MatchResult]
    ) -> None:
        definitions = InMemoryFeatureDefinitionRepository()

        for _ in range(2):
            build_feature_frame(
                stats=stats,
                results=results,
                definitions=definitions,
                entity_ids=[],
                as_of=AS_OF,
            )

        assert len(definitions.registrations) == 2  # called twice
        assert len(definitions._definitions) == 1  # but stored once

    def test_an_entity_with_nothing_computable_is_omitted(
        self,
        stats: RecordRepository[MatchTeamStats],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
    ) -> None:
        definitions = InMemoryFeatureDefinitionRepository()

        frame = build_feature_frame(
            stats=stats,
            results=results,
            definitions=definitions,
            entity_ids=[arsenal],
            as_of=AS_OF,
        )

        assert frame.rows == ()

    def test_a_computed_row_is_included_and_matches_the_definition(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        _add_match(
            fixtures,
            results,
            stats,
            make_fixture,
            make_result,
            make_match_team_stats,
            kickoff=T0,
            home_goals=2,
            away_goals=0,
            team="Arsenal",
            is_home=True,
            expected_goals=1.2,
            expected_goals_against=0.4,
        )
        definitions = InMemoryFeatureDefinitionRepository()

        frame = build_feature_frame(
            stats=stats,
            results=results,
            definitions=definitions,
            entity_ids=[arsenal],
            as_of=AS_OF,
        )

        row = frame.get(arsenal)
        assert row is not None
        assert set(row.values.keys()) == set(DEFINITION.feature_names)
        assert frame.feature_set == NAME
        assert frame.feature_set_version == VERSION
        assert frame.as_of == AS_OF

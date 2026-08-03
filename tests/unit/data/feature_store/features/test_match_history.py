"""Tests for soccer_quant.data.feature_store.features.match_history.

The join is the risky part: it must orient goals-for/against correctly
for both home and away matches, skip fixtures with no finished result,
ignore fixtures the team was not in, and — since it reads through
`PointInTimeView` — respect the same point-in-time cutoff the rest of the
feature store depends on.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.types import MatchStatus
from soccer_quant.data.feature_store.features.match_history import team_match_history
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.storage.ports import RecordRepository

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
T1 = datetime(2026, 1, 8, 12, 0, tzinfo=UTC)
AS_OF = datetime(2026, 6, 1, tzinfo=UTC)


def _views(
    fixtures: RecordRepository[Fixture],
    results: RecordRepository[MatchResult],
    as_of: datetime = AS_OF,
) -> tuple[PointInTimeView[Fixture], PointInTimeView[MatchResult]]:
    return PointInTimeView(fixtures, as_of), PointInTimeView(results, as_of)


class TestTeamMatchHistory:
    def test_a_home_win_is_oriented_correctly(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 2, 1)])

        history = team_match_history(*_views(fixtures, results), arsenal)

        assert len(history) == 1
        match = history[0]
        assert match.is_home is True
        assert match.goals_for == 2
        assert match.goals_against == 1
        assert match.points == 3

    def test_an_away_loss_is_oriented_correctly(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        chelsea: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 2, 1)])

        history = team_match_history(*_views(fixtures, results), chelsea)

        assert len(history) == 1
        match = history[0]
        assert match.is_home is False
        assert match.goals_for == 1
        assert match.goals_against == 2
        assert match.points == 0

    def test_a_draw_scores_one_point(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 1, 1)])

        history = team_match_history(*_views(fixtures, results), arsenal)

        assert history[0].points == 1

    def test_fixtures_the_team_did_not_play_in_are_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Chelsea", "Liverpool", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 1, 1)])

        assert team_match_history(*_views(fixtures, results), arsenal) == []

    def test_a_fixture_with_no_result_is_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
    ) -> None:
        fixtures.add_all([make_fixture("Arsenal", "Chelsea", T0, status=MatchStatus.SCHEDULED)])

        assert team_match_history(*_views(fixtures, results), arsenal) == []

    def test_an_abandoned_result_is_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        # A terminal status a MatchResult *can* be constructed for, but
        # whose scoreline `has_countable_result` still excludes — distinct
        # from a non-terminal status, which MatchResult's own validator
        # refuses to construct a result for at all.
        fixture = make_fixture("Arsenal", "Chelsea", T0, status=MatchStatus.ABANDONED)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 1, 0, status=MatchStatus.ABANDONED)])

        assert team_match_history(*_views(fixtures, results), arsenal) == []

    def test_matches_are_returned_oldest_first(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        older = make_fixture("Arsenal", "Chelsea", T0)
        newer = make_fixture("Liverpool", "Arsenal", T1)
        fixtures.add_all([newer, older])  # inserted out of order
        results.add_all([make_result(older, 1, 0), make_result(newer, 0, 2)])

        history = team_match_history(*_views(fixtures, results), arsenal)

        assert [m.kickoff_utc for m in history] == [T0, T1]

    def test_a_fact_ingested_after_as_of_is_not_seen(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        late = datetime(2026, 12, 1, tzinfo=UTC)
        fixture = make_fixture("Arsenal", "Chelsea", T0, ingested_at=late)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 2, 0, ingested_at=late)])

        assert team_match_history(*_views(fixtures, results, AS_OF), arsenal) == []

"""Tests for soccer_quant.data.feature_store.features.league_history.

The join must orient home/away goals correctly, skip fixtures with no
countable result, narrow by competition/season when asked, respect the
point-in-time cutoff, and return matches oldest first — the same
properties `test_match_history.py` checks for the team-scoped join, since
this is the same join at league scope.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.feature_store.features.league_history import league_match_history
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.schemas.envelope import SourceRef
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


class TestLeagueMatchHistory:
    def test_a_finished_match_is_oriented_correctly(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 2, 1)])

        history = league_match_history(*_views(fixtures, results))

        assert len(history) == 1
        match = history[0]
        assert match.fixture_id == fixture.canonical_id
        assert match.home_team_id == fixture.home_team_id
        assert match.away_team_id == fixture.away_team_id
        assert match.home_goals == 2
        assert match.away_goals == 1
        assert match.kickoff_utc == T0

    def test_a_fixture_with_no_result_is_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
    ) -> None:
        fixtures.add_all([make_fixture("Arsenal", "Chelsea", T0, status=MatchStatus.SCHEDULED)])

        assert league_match_history(*_views(fixtures, results)) == []

    def test_an_abandoned_result_is_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0, status=MatchStatus.ABANDONED)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 1, 0, status=MatchStatus.ABANDONED)])

        assert league_match_history(*_views(fixtures, results)) == []

    def test_matches_are_returned_oldest_first(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        older = make_fixture("Arsenal", "Chelsea", T0)
        newer = make_fixture("Liverpool", "Arsenal", T1)
        fixtures.add_all([newer, older])  # inserted out of order
        results.add_all([make_result(older, 1, 0), make_result(newer, 0, 2)])

        history = league_match_history(*_views(fixtures, results))

        assert [m.kickoff_utc for m in history] == [T0, T1]

    def test_a_fact_ingested_after_as_of_is_not_seen(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        late = datetime(2026, 12, 1, tzinfo=UTC)
        fixture = make_fixture("Arsenal", "Chelsea", T0, ingested_at=late)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 2, 0, ingested_at=late)])

        assert league_match_history(*_views(fixtures, results, AS_OF)) == []

    def test_narrowed_to_one_competition_excludes_another_leagues_fixture(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        in_league = make_fixture("Arsenal", "Chelsea", T0)
        other_competition_id = derive_canonical_id(EntityType.COMPETITION, "Other League", "OTH")
        other_season_id = derive_canonical_id(EntityType.SEASON, other_competition_id, "2025-2026")
        out_of_league = Fixture(
            competition_id=other_competition_id,
            season_id=other_season_id,
            home_team_id=derive_canonical_id(EntityType.TEAM, "Real Madrid"),
            away_team_id=derive_canonical_id(EntityType.TEAM, "Barcelona"),
            kickoff_utc=T0,
            status=MatchStatus.FINISHED,
            ingested_at=T0,
            sources=(
                SourceRef(
                    provider_id="fake_provider", provider_native_id="rm-fcb", retrieved_at=T0
                ),
            ),
        )
        fixtures.add_all([in_league, out_of_league])
        out_of_league_result = MatchResult(
            fixture_id=out_of_league.canonical_id,
            kickoff_utc=T0,
            full_time=Score(home=3, away=1),
            status=MatchStatus.FINISHED,
            ingested_at=T0,
            sources=(
                SourceRef(
                    provider_id="fake_provider", provider_native_id="rm-fcb", retrieved_at=T0
                ),
            ),
        )
        results.add_all([make_result(in_league, 1, 1), out_of_league_result])

        history = league_match_history(
            *_views(fixtures, results), competition_id=in_league.competition_id
        )

        assert len(history) == 1
        assert history[0].fixture_id == in_league.canonical_id

    def test_narrowed_to_one_season_excludes_another_seasons_fixture(
        self,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        this_season = make_fixture("Arsenal", "Chelsea", T0)
        other_season_id = derive_canonical_id(
            EntityType.SEASON, this_season.competition_id, "2024-2025"
        )
        other_season = Fixture(
            competition_id=this_season.competition_id,
            season_id=other_season_id,
            home_team_id=this_season.home_team_id,
            away_team_id=this_season.away_team_id,
            kickoff_utc=T1,
            status=MatchStatus.FINISHED,
            ingested_at=T1,
            sources=(
                SourceRef(
                    provider_id="fake_provider", provider_native_id="prior-season", retrieved_at=T1
                ),
            ),
        )
        fixtures.add_all([this_season, other_season])
        other_season_result = MatchResult(
            fixture_id=other_season.canonical_id,
            kickoff_utc=T1,
            full_time=Score(home=2, away=2),
            status=MatchStatus.FINISHED,
            ingested_at=T1,
            sources=(
                SourceRef(
                    provider_id="fake_provider", provider_native_id="prior-season", retrieved_at=T1
                ),
            ),
        )
        results.add_all([make_result(this_season, 1, 1), other_season_result])

        history = league_match_history(*_views(fixtures, results), season_id=this_season.season_id)

        assert len(history) == 1
        assert history[0].fixture_id == this_season.canonical_id

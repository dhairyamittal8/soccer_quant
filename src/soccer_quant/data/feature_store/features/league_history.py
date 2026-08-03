"""Every finished match across a competition/season, joined from `Fixture`
and `MatchResult`.

`match_history.team_match_history` reads one team's history at a time; the
goal-scoring models (`models/poisson`, `models/dixon_coles`) need the whole
league's match history at once to fit attack/defence parameters jointly
across every team in one pass. This is that join. §5.6 names the feature
store as the only place permitted to join across entities to produce model
inputs — this module is that join for league-wide model fitting, exactly as
`match_history.py` is it for team-scoped features, so models are handed
already-joined, point-in-time-correct match data rather than reading
`Fixture`/`MatchResult` directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.schemas.fixture import Fixture, MatchResult


@dataclass(frozen=True, slots=True)
class LeagueMatch:
    """One finished match between two teams, from a league-wide perspective."""

    fixture_id: CanonicalId
    home_team_id: CanonicalId
    away_team_id: CanonicalId
    home_goals: int
    away_goals: int
    kickoff_utc: datetime


def league_match_history(
    fixtures: PointInTimeView[Fixture],
    results: PointInTimeView[MatchResult],
    *,
    competition_id: CanonicalId | None = None,
    season_id: CanonicalId | None = None,
) -> list[LeagueMatch]:
    """Every finished match known as of the views' shared `as_of`, oldest first.

    Optionally narrowed to one competition and/or season — the normal shape
    of a model-fitting call, since attack/defence strength is meaningful only
    within one league's scoring environment. A fixture with no registered
    result, or one whose result does not have `MatchStatus.has_countable_result`,
    is skipped, mirroring `team_match_history`'s own rule and for the same
    reason: an abandoned or otherwise uncountable scoreline must not be
    treated as a played match.
    """
    matches: list[LeagueMatch] = []
    for fixture in fixtures.iter_records():
        if competition_id is not None and fixture.competition_id != competition_id:
            continue
        if season_id is not None and fixture.season_id != season_id:
            continue

        result_id = derive_canonical_id(EntityType.MATCH_RESULT, fixture.canonical_id)
        result = results.get(result_id)
        if result is None or not result.status.has_countable_result:
            continue

        matches.append(
            LeagueMatch(
                fixture_id=fixture.canonical_id,
                home_team_id=fixture.home_team_id,
                away_team_id=fixture.away_team_id,
                home_goals=result.full_time.home,
                away_goals=result.full_time.away,
                kickoff_utc=fixture.kickoff_utc,
            )
        )

    matches.sort(key=lambda match: match.kickoff_utc)
    return matches

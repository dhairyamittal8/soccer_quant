"""One team's chronological match history, joined from `Fixture` and
`MatchResult`.

§5.6 names the feature store as the only place permitted to join across
entities to produce model inputs — this is that join, shared by every
feature module in this package rather than reimplemented per module.
Neither `Fixture` nor `MatchResult` alone carries what a team-level
feature needs: `Fixture` knows who played and when but not the score,
`MatchResult` knows the score but not which teams played (ADR-0009's own
lineage discussion notes the same shape of gap for Bronze content hashes).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.schemas.fixture import Fixture, MatchResult


@dataclass(frozen=True, slots=True)
class TeamMatch:
    """One finished match, from one team's perspective."""

    kickoff_utc: datetime
    is_home: bool
    goals_for: int
    goals_against: int
    venue_id: CanonicalId | None

    @property
    def points(self) -> int:
        """3 for a win, 1 for a draw, 0 for a loss."""
        if self.goals_for > self.goals_against:
            return 3
        if self.goals_for == self.goals_against:
            return 1
        return 0


def team_match_history(
    fixtures: PointInTimeView[Fixture],
    results: PointInTimeView[MatchResult],
    team_id: CanonicalId,
) -> list[TeamMatch]:
    """Every finished match `team_id` played, as known at the views' shared
    `as_of`, oldest first.

    Both views must be built from the same `as_of` — every feature module
    in this package constructs them together for exactly that reason, so
    there is no separate check for it here.

    A fixture with no registered result, or one whose result does not have
    `MatchStatus.has_countable_result` (only `FINISHED` does — an
    `ABANDONED` match's scoreline is excluded too, per that property's own
    reasoning), is skipped.
    """
    matches: list[TeamMatch] = []
    for fixture in fixtures.iter_records():
        is_home = fixture.home_team_id == team_id
        if not is_home and fixture.away_team_id != team_id:
            continue

        result_id = derive_canonical_id(EntityType.MATCH_RESULT, fixture.canonical_id)
        result = results.get(result_id)
        if result is None or not result.status.has_countable_result:
            continue

        goals_for = result.full_time.home if is_home else result.full_time.away
        goals_against = result.full_time.away if is_home else result.full_time.home
        matches.append(
            TeamMatch(
                kickoff_utc=fixture.kickoff_utc,
                is_home=is_home,
                goals_for=goals_for,
                goals_against=goals_against,
                venue_id=fixture.venue_id,
            )
        )

    matches.sort(key=lambda match: match.kickoff_utc)
    return matches

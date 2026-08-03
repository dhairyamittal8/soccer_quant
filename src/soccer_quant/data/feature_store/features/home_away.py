"""Home/away performance: how a team's points and goal rate differ between
its home and away matches, built on `match_history.team_match_history`.

Unlike `recent_form`, this feature set is deliberately unwindowed — it
splits a team's entire known history by venue rather than by recency, per
`docs/ROADMAP.md`'s M4 initial feature set ("home/away splits"). A team can
have history on one side of the split and none on the other (e.g. early in
a season, or a newly promoted team with no away fixtures ingested yet); the
per-side and advantage features are `None` rather than a division by zero
in that case, matching `rest_and_scheduling.travel_flag`'s own precedent
for "computable in general, but not for this entity yet."
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from soccer_quant.core.identifiers import CanonicalId, EntityType
from soccer_quant.data.feature_store.features.match_history import TeamMatch, team_match_history
from soccer_quant.data.feature_store.ports import FeatureValue, PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture, MatchResult

NAME = "home_away"
VERSION = "v1"

_DEFINED_AT = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)
"""Fixed, not `datetime.now()` — see `recent_form._DEFINED_AT`'s docstring
for why: `FeatureDefinition` equality backs idempotent registration."""

DEFINITION = FeatureDefinition(
    name=NAME,
    version=VERSION,
    description=(
        "Points-per-match and goals-for rate, split by home/away venue, "
        "plus the home-minus-away advantage on each, over a team's full "
        "known history as of the query cutoff."
    ),
    entity_type=EntityType.TEAM,
    feature_names=(
        "home_ppg",
        "away_ppg",
        "home_goals_for_avg",
        "away_goals_for_avg",
        "home_advantage_ppg",
        "home_advantage_goals_for",
    ),
    source_entity_types=(EntityType.FIXTURE, EntityType.MATCH_RESULT),
    transformation_version="1",
    created_at=_DEFINED_AT,
)


def _average(matches: list[TeamMatch], value: Callable[[TeamMatch], int]) -> float | None:
    """The mean of `value` (e.g. `.points` or `.goals_for`) across `matches`,
    or `None` if `matches` is empty — there is nothing to average."""
    if not matches:
        return None
    return sum(value(match) for match in matches) / len(matches)


def compute(
    fixtures: PointInTimeView[Fixture],
    results: PointInTimeView[MatchResult],
    team_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    """Home/away split features for `team_id`.

    Returns `None` if the team has no finished matches as of the views'
    `as_of` — nothing computable, not an error (`ports.py`'s own
    `get_features` contract). If the team has history on only one side of
    the split, that side's features and both advantage features are
    `None`, rather than a divide-by-zero on the missing side.
    """
    history = team_match_history(fixtures, results, team_id)
    if not history:
        return None

    home_matches = [match for match in history if match.is_home]
    away_matches = [match for match in history if not match.is_home]

    home_ppg = _average(home_matches, lambda match: match.points)
    away_ppg = _average(away_matches, lambda match: match.points)
    home_goals_for_avg = _average(home_matches, lambda match: match.goals_for)
    away_goals_for_avg = _average(away_matches, lambda match: match.goals_for)

    home_advantage_ppg: FeatureValue = None
    if home_ppg is not None and away_ppg is not None:
        home_advantage_ppg = home_ppg - away_ppg

    home_advantage_goals_for: FeatureValue = None
    if home_goals_for_avg is not None and away_goals_for_avg is not None:
        home_advantage_goals_for = home_goals_for_avg - away_goals_for_avg

    return {
        "home_ppg": home_ppg,
        "away_ppg": away_ppg,
        "home_goals_for_avg": home_goals_for_avg,
        "away_goals_for_avg": away_goals_for_avg,
        "home_advantage_ppg": home_advantage_ppg,
        "home_advantage_goals_for": home_advantage_goals_for,
    }

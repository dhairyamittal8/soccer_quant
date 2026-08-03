"""Recent form: rolling points and goal rates over a team's most recent
matches, built on `match_history.team_match_history`.

Two explicit windows only — 5 and 10 matches, per docs/ROADMAP.md's M4
initial feature set ("rolling 5-match form, rolling 10-match form"). The
four rate features (points per match, goals for/against, goal difference)
have no window specified in that list, so they share the 10-match window
rather than introducing a third, undocumented one; a shorter- or
longer-window variant is easy to add as a new version if a model actually
needs it (`FeatureDefinition.version` exists for exactly that).
"""

from __future__ import annotations

from datetime import UTC, datetime

from soccer_quant.core.identifiers import CanonicalId, EntityType
from soccer_quant.data.feature_store.features.match_history import TeamMatch, team_match_history
from soccer_quant.data.feature_store.ports import FeatureValue, PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture, MatchResult

NAME = "recent_form"
VERSION = "v1"

_DEFINED_AT = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)
"""When this feature definition was authored — fixed, not `datetime.now()`.

`FeatureDefinition` is compared by full equality for its idempotent-
registration check (`FeatureDefinitionRepository.register`); a `created_at`
recomputed on every build would make the second build of the same version
look like a redefinition of the first, and raise `ImmutabilityError`.
"""

DEFINITION = FeatureDefinition(
    name=NAME,
    version=VERSION,
    description=(
        "Rolling recent-form signals: points and goal rates over a team's "
        "last 5 and last 10 finished matches."
    ),
    entity_type=EntityType.TEAM,
    feature_names=(
        "form_points_last5",
        "form_points_last10",
        "points_per_match_last10",
        "goals_for_last10",
        "goals_against_last10",
        "goal_difference_last10",
    ),
    source_entity_types=(EntityType.FIXTURE, EntityType.MATCH_RESULT),
    transformation_version="1",
    created_at=_DEFINED_AT,
)


def _points_sum(matches: list[TeamMatch]) -> int:
    return sum(match.points for match in matches)


def compute(
    fixtures: PointInTimeView[Fixture],
    results: PointInTimeView[MatchResult],
    team_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    """Recent-form features for `team_id`.

    Returns `None` if the team has no finished matches as of the views'
    `as_of` — nothing computable, not an error (`ports.py`'s own
    `get_features` contract).
    """
    history = team_match_history(fixtures, results, team_id)
    if not history:
        return None

    last5 = history[-5:]
    last10 = history[-10:]
    n10 = len(last10)
    goals_for_10 = sum(match.goals_for for match in last10)
    goals_against_10 = sum(match.goals_against for match in last10)

    return {
        "form_points_last5": float(_points_sum(last5)),
        "form_points_last10": float(_points_sum(last10)),
        "points_per_match_last10": _points_sum(last10) / n10,
        "goals_for_last10": goals_for_10 / n10,
        "goals_against_last10": goals_against_10 / n10,
        "goal_difference_last10": (goals_for_10 - goals_against_10) / n10,
    }

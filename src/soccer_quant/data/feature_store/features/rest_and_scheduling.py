"""Rest & scheduling: how recently and how often a team has played, and
whether its ground changed since its last match.

Built on the same `match_history.team_match_history` join as
`recent_form`. All four features read `PointInTimeView.as_of` as "now" —
they describe a team's schedule *as of the query cutoff*, not relative to
some future fixture the store is not asked about (`ports.py`'s
`get_features` takes `entity_ids` and `as_of`, not a specific upcoming
fixture).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from soccer_quant.core.identifiers import CanonicalId, EntityType
from soccer_quant.data.feature_store.features.match_history import team_match_history
from soccer_quant.data.feature_store.ports import FeatureValue, PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture, MatchResult

NAME = "rest_and_scheduling"
VERSION = "v1"

_DEFINED_AT = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)
"""Fixed, not `datetime.now()` — see `recent_form._DEFINED_AT`'s docstring
for why: `FeatureDefinition` equality backs idempotent registration."""

_CONGESTION_WINDOW = timedelta(days=14)

DEFINITION = FeatureDefinition(
    name=NAME,
    version=VERSION,
    description=(
        "How recently and how often a team has played, and whether its "
        "ground changed since its previous match, as of the query cutoff."
    ),
    entity_type=EntityType.TEAM,
    feature_names=(
        "days_since_previous_match",
        "fixture_congestion_14d",
        "home_away_streak",
        "travel_flag",
    ),
    source_entity_types=(EntityType.FIXTURE, EntityType.MATCH_RESULT),
    transformation_version="1",
    created_at=_DEFINED_AT,
)


def compute(
    fixtures: PointInTimeView[Fixture],
    results: PointInTimeView[MatchResult],
    team_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    """Rest & scheduling features for `team_id`.

    Returns `None` if the team has no finished matches as of the views'
    `as_of` — there is no "previous match" to measure anything from.
    """
    history = team_match_history(fixtures, results, team_id)
    if not history:
        return None

    as_of = fixtures.as_of
    last_match = history[-1]

    days_since_previous_match = (as_of - last_match.kickoff_utc).total_seconds() / 86400.0

    congestion_cutoff = as_of - _CONGESTION_WINDOW
    fixture_congestion_14d = float(
        sum(1 for match in history if match.kickoff_utc >= congestion_cutoff)
    )

    streak_is_home = last_match.is_home
    streak_length = 0
    for match in reversed(history):
        if match.is_home != streak_is_home:
            break
        streak_length += 1
    home_away_streak = float(streak_length if streak_is_home else -streak_length)

    travel_flag: FeatureValue = None
    if len(history) >= 2:
        previous_venue = history[-2].venue_id
        current_venue = last_match.venue_id
        if previous_venue is not None and current_venue is not None:
            travel_flag = 1.0 if previous_venue != current_venue else 0.0

    return {
        "days_since_previous_match": days_since_previous_match,
        "fixture_congestion_14d": fixture_congestion_14d,
        "home_away_streak": home_away_streak,
        "travel_flag": travel_flag,
    }

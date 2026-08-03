"""Pre-match Elo: each side's rating going into a fixture, their
difference, and each side's recent rating trend, from `TeamRating` history
(`ClubEloProvider`, M5 commit 1).

Fixture-scoped, unlike `recent_form`/`rest_and_scheduling`/`home_away`,
which are all team-scoped: a fixture's Elo features need *both* teams'
ratings at once to express `elo_diff`, so `entity_ids` here are fixture
IDs, and `compute` reads the fixture record itself to find which two teams
to look up.

Point-in-time correctness has two independent halves here, and both must
hold. `PointInTimeView` bounds `ingested_at` structurally, same as every
other feature module — a rating this system learned about after the
query's `as_of` cutoff is invisible, full stop. That alone is not enough
for a rating series, though: `TeamRating.as_of` is *when the rating became
effective in the world*, and a naive "latest known rating" could pick one
whose validity period starts on or after the fixture's own kickoff date —
a rating ClubElo computed *from* this match's result, which would leak the
outcome being predicted straight into a supposedly pre-match feature. The
`as_of < kickoff_date` filter below is the second half: pre-match means
strictly before kickoff day, not merely known-by `as_of`.
"""

from __future__ import annotations

from datetime import UTC, datetime

from soccer_quant.core.identifiers import CanonicalId, EntityType
from soccer_quant.data.feature_store.ports import FeatureValue, PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.schemas.observations import TeamRating

NAME = "elo_ratings"
VERSION = "v1"

_DEFINED_AT = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)
"""Fixed, not `datetime.now()` — see `recent_form._DEFINED_AT`'s docstring
for why: `FeatureDefinition` equality backs idempotent registration."""

_TREND_WINDOW = 5
"""How many rating periods back `*_elo_trend_5` compares against — the same
5-period window `recent_form.form_points_last5` uses for its own rolling
signal, so the two "recent trend" features across this package share one
convention rather than each module inventing its own window size."""

DEFINITION = FeatureDefinition(
    name=NAME,
    version=VERSION,
    description=(
        "Each side's pre-match Elo rating, their difference, and each "
        "side's rating trend over its last 5 rating changes, as of the "
        "query cutoff."
    ),
    entity_type=EntityType.FIXTURE,
    feature_names=(
        "home_elo",
        "away_elo",
        "elo_diff",
        "home_elo_trend_5",
        "away_elo_trend_5",
    ),
    source_entity_types=(EntityType.FIXTURE, EntityType.TEAM_RATING),
    transformation_version="1",
    created_at=_DEFINED_AT,
)


def _pre_match_ratings(
    ratings: PointInTimeView[TeamRating], team_id: CanonicalId, kickoff_utc: datetime
) -> list[TeamRating]:
    """`team_id`'s rating history strictly before `kickoff_utc`'s date,
    oldest first.

    A team newly promoted, relegated out of scope, or simply not yet
    covered by `ClubEloProvider`'s `_CLUB_SLUGS` table has no rows here —
    an empty list, not an error, which `compute` treats as "nothing
    computable for this side" rather than failing the whole fixture.
    """
    kickoff_date = kickoff_utc.date()
    history = [
        rating
        for rating in ratings.iter_records()
        if rating.team_id == team_id and rating.as_of < kickoff_date
    ]
    history.sort(key=lambda rating: rating.as_of)
    return history


def _trend(history: list[TeamRating], window: int) -> float | None:
    """Change in rating over the last `window` rating periods, or `None`
    if there are not yet `window` periods of history to compare against —
    the same "insufficient history" shape `recent_form`'s windows use."""
    if len(history) <= window:
        return None
    return history[-1].rating - history[-1 - window].rating


def compute(
    fixtures: PointInTimeView[Fixture],
    ratings: PointInTimeView[TeamRating],
    fixture_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    """Pre-match Elo features for `fixture_id`.

    Returns `None` if the fixture itself is not known as of the views'
    `as_of`, or if *neither* side has any pre-match rating history —
    nothing computable, not an error. A fixture with history on only one
    side (one team rated, the other not yet covered) still returns a row,
    with the uncovered side's features `None` rather than blocking the
    covered side's.
    """
    fixture = fixtures.get(fixture_id)
    if fixture is None:
        return None

    home_history = _pre_match_ratings(ratings, fixture.home_team_id, fixture.kickoff_utc)
    away_history = _pre_match_ratings(ratings, fixture.away_team_id, fixture.kickoff_utc)
    if not home_history and not away_history:
        return None

    home_elo = home_history[-1].rating if home_history else None
    away_elo = away_history[-1].rating if away_history else None

    elo_diff: FeatureValue = None
    if home_elo is not None and away_elo is not None:
        elo_diff = home_elo - away_elo

    return {
        "home_elo": home_elo,
        "away_elo": away_elo,
        "elo_diff": elo_diff,
        "home_elo_trend_5": _trend(home_history, _TREND_WINDOW),
        "away_elo_trend_5": _trend(away_history, _TREND_WINDOW),
    }

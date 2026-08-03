"""Squad availability: how many of a team's tracked players are injured,
suspended, or doubtful, and how much that picture has churned recently,
from the FPL provider's `PlayerAvailability` records (M7 commit 3).

Team-scoped, like `recent_form`/`home_away`, but reads no `Fixture` data at
all — `PlayerAvailability` already carries `team_id` directly, so there is
no join to perform. It still goes through `build.build_feature_frame`
rather than `xg_form`'s bespoke wiring: that generic only requires a
`Fixture` view be *passed*, not that a transform *read* it, so this module
simply takes and ignores its first argument (`_fixtures`) — no new build
wiring needed for a feature set with one secondary type, even one that
happens not to need `Fixture`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from soccer_quant.core.identifiers import CanonicalId, EntityType
from soccer_quant.data.feature_store.ports import FeatureValue, PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.schemas.observations import PlayerAvailability, PlayerAvailabilityStatus

NAME = "player_availability"
VERSION = "v1"

_DEFINED_AT = datetime(2026, 8, 4, 12, 0, tzinfo=UTC)
"""Fixed, not `datetime.now()` — see `recent_form._DEFINED_AT`'s docstring
for why: `FeatureDefinition` equality backs idempotent registration."""

_CONTINUITY_WINDOW = timedelta(days=14)

DEFINITION = FeatureDefinition(
    name=NAME,
    version=VERSION,
    description=(
        "Counts of a team's tracked players by availability status "
        "(injured, suspended, doubtful) as of the query cutoff, and a "
        "14-day squad continuity index measuring how much that picture "
        "has changed recently, from FPL player-status data."
    ),
    entity_type=EntityType.TEAM,
    feature_names=(
        "players_injured",
        "players_suspended",
        "players_doubtful",
        "players_unavailable_total",
        "squad_continuity_14d",
    ),
    source_entity_types=(EntityType.PLAYER_AVAILABILITY,),
    transformation_version="1",
    created_at=_DEFINED_AT,
)


def _latest_status_by_player(
    availability: PointInTimeView[PlayerAvailability], team_id: CanonicalId
) -> dict[CanonicalId, PlayerAvailability]:
    """Each of `team_id`'s tracked players' most recent known status, as of
    the view's `as_of`.

    "Tracked" means the player has appeared in `PlayerAvailability` at
    least once — `fpl.py`'s own `parse` never emits a row for a player who
    has always been available, so a player absent here is presumed fit
    rather than presumed untracked; that presumption is this feature set's
    documented limitation, not a bug, since there is no "still available"
    row to point-in-time filter in the first place.
    """
    latest: dict[CanonicalId, PlayerAvailability] = {}
    for record in availability.iter_records():
        if record.team_id != team_id:
            continue
        current = latest.get(record.player_id)
        if current is None or record.as_of > current.as_of:
            latest[record.player_id] = record
    return latest


def compute(
    _fixtures: PointInTimeView[Fixture],
    availability: PointInTimeView[PlayerAvailability],
    team_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    """Availability features for `team_id`.

    Returns `None` if the team has no tracked availability record at all
    as of the view's `as_of` — nothing computable, not an error (`ports.py`'s
    own `get_features` contract).
    """
    latest = _latest_status_by_player(availability, team_id)
    if not latest:
        return None

    injured = sum(1 for r in latest.values() if r.status is PlayerAvailabilityStatus.INJURED)
    suspended = sum(1 for r in latest.values() if r.status is PlayerAvailabilityStatus.SUSPENDED)
    doubtful = sum(1 for r in latest.values() if r.status is PlayerAvailabilityStatus.DOUBTFUL)

    continuity_cutoff = availability.as_of - _CONTINUITY_WINDOW
    recently_updated = sum(1 for r in latest.values() if r.as_of >= continuity_cutoff)
    squad_continuity_14d = 1.0 - recently_updated / len(latest)

    return {
        "players_injured": float(injured),
        "players_suspended": float(suspended),
        "players_doubtful": float(doubtful),
        "players_unavailable_total": float(injured + suspended),
        "squad_continuity_14d": squad_continuity_14d,
    }

"""A referee's own tendencies: how many cards and fouls their matches
average, and whether they skew toward the home or away side, from
`football_data_co_uk`'s `RefereeMatchStats` records (M7 commit 5).

Referee-scoped, not team- or fixture-scoped: the entity this feature set
describes is the official, so it goes through `build.build_feature_frame`
the same way `player_availability.py` does -- reading no `Fixture` data
(`RefereeMatchStats` already carries `kickoff_utc` and `fixture_id`
directly, no join needed), so `_fixtures` is bound but unused.
"""

from __future__ import annotations

from datetime import UTC, datetime

from soccer_quant.core.identifiers import CanonicalId, EntityType
from soccer_quant.data.feature_store.ports import FeatureValue, PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.schemas.observations import RefereeMatchStats

NAME = "referee_form"
VERSION = "v1"

_DEFINED_AT = datetime(2026, 8, 4, 12, 0, tzinfo=UTC)
"""Fixed, not `datetime.now()` -- see `recent_form._DEFINED_AT`'s docstring
for why: `FeatureDefinition` equality backs idempotent registration."""

DEFINITION = FeatureDefinition(
    name=NAME,
    version=VERSION,
    description=(
        "A referee's own historical tendencies as of the query cutoff: "
        "matches officiated, average cards and fouls per match, and a "
        "home/away card bias, from football-data.co.uk's per-match "
        "officiating records."
    ),
    entity_type=EntityType.REFEREE,
    feature_names=(
        "matches_officiated_count",
        "avg_yellow_cards_per_match",
        "avg_red_cards_per_match",
        "avg_fouls_per_match",
        "home_card_bias",
    ),
    source_entity_types=(EntityType.REFEREE_MATCH_STATS,),
    transformation_version="1",
    created_at=_DEFINED_AT,
)


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def compute(
    _fixtures: PointInTimeView[Fixture],
    referee_stats: PointInTimeView[RefereeMatchStats],
    referee_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    """Officiating-history features for `referee_id`.

    Returns `None` if the referee has no known match at all as of the
    view's `as_of` -- nothing computable, not an error (`ports.py`'s own
    `get_features` contract). Per-match card/foul values are averaged only
    over matches where that particular field was actually reported --
    football-data.co.uk's archive has gaps, and a match missing a fouls
    count must not be treated as a match with zero fouls.
    """
    records = [r for r in referee_stats.iter_records() if r.referee_id == referee_id]
    if not records:
        return None

    yellow_totals: list[float] = []
    red_totals: list[float] = []
    foul_totals: list[float] = []
    card_biases: list[float] = []
    for record in records:
        if record.home_yellow_cards is not None and record.away_yellow_cards is not None:
            yellow_totals.append(float(record.home_yellow_cards + record.away_yellow_cards))
        if record.home_red_cards is not None and record.away_red_cards is not None:
            red_totals.append(float(record.home_red_cards + record.away_red_cards))
        if record.home_fouls is not None and record.away_fouls is not None:
            foul_totals.append(float(record.home_fouls + record.away_fouls))
        if (
            record.home_yellow_cards is not None
            and record.away_yellow_cards is not None
            and record.home_red_cards is not None
            and record.away_red_cards is not None
        ):
            home_cards = record.home_yellow_cards + record.home_red_cards
            away_cards = record.away_yellow_cards + record.away_red_cards
            card_biases.append(float(home_cards - away_cards))

    return {
        "matches_officiated_count": float(len(records)),
        "avg_yellow_cards_per_match": _mean(yellow_totals),
        "avg_red_cards_per_match": _mean(red_totals),
        "avg_fouls_per_match": _mean(foul_totals),
        "home_card_bias": _mean(card_biases),
    }

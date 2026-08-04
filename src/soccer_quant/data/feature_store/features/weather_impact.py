"""Matchday weather, and two derived impact flags, from Open-Meteo's
historical archive (`data/providers/open_meteo.py`, M7 commit 4).

Fixture-scoped, like `elo.py` — one row per match, needing both teams
resolved... except weather needs no team resolution at all, only the
fixture's own identity (to confirm it is known as of the cutoff) and its
`WeatherObservation`. It still fits `build.build_feature_frame`'s existing
generic exactly (`Fixture` view plus one other Silver type), unlike
`xg_form`/`player_availability`, so no new build wiring was needed here
either.

Travel/weather interaction: `rest_and_scheduling.travel_flag` (M4.5) is
already an independently retrievable fixture-scoped Feature Store
definition. Combining it with this module's `high_wind_flag`/
`wet_pitch_flag` (e.g. "long-distance away trip into a high-wind match") is
a downstream consumer's join across two Feature Store definitions by
`fixture_id` — exactly what the Feature Store exists to make possible — not
something this module reaches into `rest_and_scheduling`'s own internals to
compute itself.
"""

from __future__ import annotations

from datetime import UTC, datetime

from soccer_quant.core.identifiers import CanonicalId, EntityType
from soccer_quant.data.feature_store.ports import FeatureValue, PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.schemas.observations import WeatherObservation

NAME = "weather_impact"
VERSION = "v1"

_DEFINED_AT = datetime(2026, 8, 4, 12, 0, tzinfo=UTC)
"""Fixed, not `datetime.now()` — see `recent_form._DEFINED_AT`'s docstring
for why: `FeatureDefinition` equality backs idempotent registration."""

_HIGH_WIND_THRESHOLD_KPH = 30.0
"""Roughly a "fresh breeze" on the Beaufort scale — the point past which
long balls, crosses, and set pieces are commonly cited as materially
affected. A tunable threshold, not a claim of a precise physical cutoff."""

_WET_PITCH_THRESHOLD_MM = 1.0
"""Light rain or more (matchday-window average) — enough to affect pitch
and ball behaviour, distinct from a trace reading that rounds to noise."""

DEFINITION = FeatureDefinition(
    name=NAME,
    version=VERSION,
    description=(
        "Matchday-window weather (temperature, wind, precipitation, "
        "humidity) at the fixture's venue, plus high-wind and wet-pitch "
        "impact flags, from Open-Meteo's historical archive."
    ),
    entity_type=EntityType.FIXTURE,
    feature_names=(
        "temperature_c",
        "wind_kph",
        "precipitation_mm",
        "humidity_pct",
        "high_wind_flag",
        "wet_pitch_flag",
    ),
    source_entity_types=(EntityType.FIXTURE, EntityType.WEATHER_OBSERVATION),
    transformation_version="1",
    created_at=_DEFINED_AT,
)


def _latest_observation(
    weather: PointInTimeView[WeatherObservation], fixture_id: CanonicalId
) -> WeatherObservation | None:
    """The most recently known `WeatherObservation` for `fixture_id`, as of
    the view's `as_of` — matching `WeatherObservation`'s own docstring,
    which allows a forecast and a later reading to coexist as a series; the
    latest known value is the best available estimate at any given cutoff.
    """
    observations = [record for record in weather.iter_records() if record.fixture_id == fixture_id]
    if not observations:
        return None
    return max(observations, key=lambda record: record.observed_at)


def compute(
    fixtures: PointInTimeView[Fixture],
    weather: PointInTimeView[WeatherObservation],
    fixture_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    """Weather features for `fixture_id`.

    Returns `None` if the fixture itself is not known as of the view's
    `as_of`, or if it has no weather observation at all — nothing
    computable, not an error (`ports.py`'s own `get_features` contract).
    """
    fixture = fixtures.get(fixture_id)
    if fixture is None:
        return None

    observation = _latest_observation(weather, fixture_id)
    if observation is None:
        return None

    high_wind_flag: FeatureValue = None
    if observation.wind_kph is not None:
        high_wind_flag = observation.wind_kph > _HIGH_WIND_THRESHOLD_KPH

    wet_pitch_flag: FeatureValue = None
    if observation.precipitation_mm is not None:
        wet_pitch_flag = observation.precipitation_mm > _WET_PITCH_THRESHOLD_MM

    return {
        "temperature_c": observation.temperature_c,
        "wind_kph": observation.wind_kph,
        "precipitation_mm": observation.precipitation_mm,
        "humidity_pct": observation.humidity_pct,
        "high_wind_flag": high_wind_flag,
        "wet_pitch_flag": wet_pitch_flag,
    }

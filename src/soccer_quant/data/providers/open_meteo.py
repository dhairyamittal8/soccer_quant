"""`DataProvider` adapter for Open-Meteo's free historical weather archive.

`https://archive-api.open-meteo.com/v1/archive` (verified live while
building this adapter: JSON, no key, no auth) serves hourly
temperature/precipitation/wind/humidity for any latitude/longitude and date
range going back decades — exactly what `WeatherObservation` (already
defined, M2) needs, so this commit adds no new canonical schema or
`DatasetType`/`EntityType` member, only a concrete adapter against
`DatasetType.WEATHER`.

Weather is fixture-scoped, not team-scoped like `clubelo.py`/`understat.py`/
`fpl.py` — one observation belongs to one match at one venue near one
kickoff. The provider itself cannot resolve "which venue, which date" from
a fixture id alone: `fetch_raw`/`parse` are pure functions of `FetchParams`
and bytes (`ports.py`'s own contract), with no repository access to look a
fixture up. So `FetchParams.entity_ids` here is a two-element convention —
`(fixture_id, home_team_id)` — the caller already knows both, and
`home_team_id` resolves a venue through `_VENUE_COORDINATES`, the same
curated-table precedent `clubelo._CLUB_SLUGS`/`understat._TEAM_NAMES`/
`fpl._TEAM_NAMES` already establish, extended here to approximate stadium
coordinates (accurate enough for city-level weather, not claimed more
precise than that). `FetchParams.date_range` carries the single date to
fetch, `start == end`.

Open-Meteo's archive returns 24 hourly readings per day, not one reading at
an exact kickoff instant (which this provider is never told — only the
date). `parse` averages the readings across a 12:00-21:00 UTC "matchday"
window covering the vast majority of Premier League kickoff times, rather
than guessing a single hour; this is documented explicitly as a
matchday-conditions approximation, not a minute-precise kickoff reading.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any

from soccer_quant.core.exceptions import ProviderParseError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.data.providers.http import HttpClient, fetch_raw_batch
from soccer_quant.data.providers.ports import (
    CachePolicy,
    CandidateRecord,
    ComplianceFlag,
    DatasetType,
    FetchParams,
    ProviderTier,
    RateLimitPolicy,
    RawBatch,
    UpdatePattern,
)
from soccer_quant.data.schemas.envelope import SourceRef

PROVIDER_ID = "open_meteo"

_BASE_URL = "https://archive-api.open-meteo.com/v1/archive"
_HOURLY_FIELDS = "temperature_2m,precipitation,wind_speed_10m,relative_humidity_2m"
_MATCHDAY_START_HOUR = 12
_MATCHDAY_END_HOUR = 21
"""The UTC hour window averaged into one "matchday conditions" reading —
covers early-afternoon through evening kickoffs, the range the vast
majority of Premier League fixtures fall in. Not exact-kickoff precision:
see the module docstring."""

_COUNTRY = "ENG"


@dataclass(frozen=True, slots=True)
class _VenueCoordinates:
    venue_name: str
    latitude: float
    longitude: float


_VENUE_COORDINATES: Mapping[str, _VenueCoordinates] = {
    # football-data.co.uk name (matching clubelo.py's/understat.py's/
    # fpl.py's own naming) -> approximate home-ground coordinates.
    "Arsenal": _VenueCoordinates("Emirates Stadium", 51.5549, -0.1084),
    "Aston Villa": _VenueCoordinates("Villa Park", 52.5092, -1.8848),
    "Bournemouth": _VenueCoordinates("Vitality Stadium", 50.7352, -1.8380),
    "Brentford": _VenueCoordinates("Gtech Community Stadium", 51.4907, -0.2886),
    "Brighton": _VenueCoordinates("Amex Stadium", 50.8619, -0.0837),
    "Chelsea": _VenueCoordinates("Stamford Bridge", 51.4817, -0.1910),
    "Crystal Palace": _VenueCoordinates("Selhurst Park", 51.3983, -0.0855),
    "Everton": _VenueCoordinates("Goodison Park", 53.4388, -2.9663),
    "Fulham": _VenueCoordinates("Craven Cottage", 51.4749, -0.2217),
    "Ipswich": _VenueCoordinates("Portman Road", 52.0552, 1.1450),
    "Leicester": _VenueCoordinates("King Power Stadium", 52.6204, -1.1422),
    "Liverpool": _VenueCoordinates("Anfield", 53.4308, -2.9608),
    "Man City": _VenueCoordinates("Etihad Stadium", 53.4831, -2.2004),
    "Man United": _VenueCoordinates("Old Trafford", 53.4631, -2.2913),
    "Newcastle": _VenueCoordinates("St James' Park", 54.9756, -1.6217),
    "Nott'm Forest": _VenueCoordinates("City Ground", 52.9400, -1.1328),
    "Southampton": _VenueCoordinates("St Mary's Stadium", 50.9058, -1.3910),
    "Tottenham": _VenueCoordinates("Tottenham Hotspur Stadium", 51.6043, -0.0664),
    "West Ham": _VenueCoordinates("London Stadium", 51.5386, -0.0166),
    "Wolves": _VenueCoordinates("Molineux Stadium", 52.5903, -2.1300),
}
"""Curated, not exhaustive — the current Premier League, per M3's scope.
Mirrors `clubelo._CLUB_SLUGS`'s own precedent for a bounded, extend-as-
needed table rather than a general venue-resolution service."""

_VENUE_COORDINATES_BY_TEAM_ID: Mapping[CanonicalId, _VenueCoordinates] = {
    derive_canonical_id(EntityType.TEAM, name, _COUNTRY): coordinates
    for name, coordinates in _VENUE_COORDINATES.items()
}


class OpenMeteoProvider:
    """Serves `WEATHER` from Open-Meteo's free historical archive."""

    provider_id = PROVIDER_ID
    tier = ProviderTier.FREE
    compliance_flag = ComplianceFlag.REVIEW_REQUIRED
    """No published commercial-use license; free to build against, sign-off
    required before paid/live use — matches every other free adapter's own
    flag in this codebase."""

    supported_datasets = frozenset({DatasetType.WEATHER})

    def __init__(self, client: HttpClient) -> None:
        self._client = client

    def rate_limit_policy(self, _dataset: DatasetType) -> RateLimitPolicy:
        return RateLimitPolicy(max_requests=1, per_seconds=2.0)

    def cache_policy(self, _dataset: DatasetType) -> CachePolicy:
        # Indefinite, unlike every other adapter's bounded TTL: a historical
        # archive reading for a date that has already happened does not
        # change on a later fetch, the way a current squad status or a
        # republished season file can.
        return CachePolicy(cacheable=True, ttl_seconds=None)

    def update_pattern(self, _dataset: DatasetType) -> UpdatePattern:
        return UpdatePattern.FULL_SNAPSHOT

    def fetch_raw(self, dataset: DatasetType, params: FetchParams) -> RawBatch:
        if dataset not in self.supported_datasets:
            raise ValueError(f"{self.provider_id} does not serve {dataset}")
        if len(params.entity_ids) != 2:
            raise ValueError(
                f"{self.provider_id} requires exactly two entity_ids: "
                "(fixture_id, home_team_id), got "
                f"{len(params.entity_ids)}"
            )
        if params.date_range is None or params.date_range.start != params.date_range.end:
            raise ValueError(
                f"{self.provider_id} requires a single-day date_range "
                "(the fixture's kickoff date)"
            )

        fixture_id, home_team_id = params.entity_ids
        coordinates = _VENUE_COORDINATES_BY_TEAM_ID.get(home_team_id)
        if coordinates is None:
            raise ValueError(
                f"{self.provider_id} has no known venue coordinates for team {home_team_id!r}"
            )

        match_date = params.date_range.start
        url = (
            f"{_BASE_URL}?latitude={coordinates.latitude}&longitude={coordinates.longitude}"
            f"&start_date={match_date.isoformat()}&end_date={match_date.isoformat()}"
            f"&hourly={_HOURLY_FIELDS}&timezone=UTC"
        )
        batch = fetch_raw_batch(
            self._client, provider_id=self.provider_id, dataset=dataset, url=url
        )
        # Neither `fixture_id` nor the venue identity has a column of its own
        # in the response body — they only exist in which URL was fetched —
        # so both are threaded through `request_meta`, same precedent as
        # every other adapter's own `team_id`/`season_label` threading.
        venue_id = derive_canonical_id(EntityType.VENUE, coordinates.venue_name, _COUNTRY)
        request_meta = {
            **dict(batch.request_meta),
            "fixture_id": str(fixture_id),
            "venue_id": str(venue_id),
            "match_date": match_date.isoformat(),
        }
        return batch.model_copy(update={"request_meta": request_meta})

    def parse(self, raw: RawBatch) -> Sequence[CandidateRecord]:
        if raw.dataset not in self.supported_datasets:
            raise ProviderParseError(
                f"{self.provider_id} does not know how to parse {raw.dataset}",
                provider_id=self.provider_id,
            )
        fixture_id_str = raw.request_meta.get("fixture_id")
        venue_id_str = raw.request_meta.get("venue_id")
        match_date_str = raw.request_meta.get("match_date")
        if not fixture_id_str or not venue_id_str or not match_date_str:
            raise ProviderParseError(
                "raw batch has no fixture_id/venue_id/match_date in "
                f"request_meta; it was not produced by {self.provider_id}'s "
                "own fetch_raw",
                provider_id=self.provider_id,
            )
        observed_at = _matchday_midpoint(date.fromisoformat(match_date_str))

        try:
            payload: Any = json.loads(raw.payload)
        except json.JSONDecodeError as exc:
            raise ProviderParseError(
                f"could not parse payload as JSON: {exc}", provider_id=self.provider_id
            ) from exc

        candidate = _weather_candidate(
            payload, raw, CanonicalId(fixture_id_str), CanonicalId(venue_id_str), observed_at
        )
        if candidate is None:
            raise ProviderParseError(
                "payload has no usable 'hourly' block: not an Open-Meteo " "archive response",
                provider_id=self.provider_id,
            )
        return [candidate]


def _matchday_average(hourly: Any, field: str) -> float | None:
    times = hourly.get("time")
    values = hourly.get(field)
    if not isinstance(times, list) or not isinstance(values, list) or len(times) != len(values):
        return None

    window: list[float] = []
    for timestamp, value in zip(times, values, strict=False):
        if not isinstance(timestamp, str) or not isinstance(value, int | float):
            continue
        hour_part = timestamp[11:13]
        if not hour_part.isdigit():
            continue
        hour = int(hour_part)
        if _MATCHDAY_START_HOUR <= hour <= _MATCHDAY_END_HOUR:
            window.append(float(value))

    if not window:
        return None
    return sum(window) / len(window)


def _matchday_midpoint(match_date: date) -> datetime:
    """The instant `WeatherObservation.observed_at` is dated to: the
    midpoint of the averaged matchday window, on the fixture's own date —
    not `RawBatch.fetched_at`, which is when *this system* happened to poll
    the archive and has no bearing on when the weather itself occurred.
    """
    midpoint_hour = (_MATCHDAY_START_HOUR + _MATCHDAY_END_HOUR) // 2
    return datetime.combine(match_date, time(hour=midpoint_hour), tzinfo=UTC)


def _weather_candidate(
    payload: object,
    raw: RawBatch,
    fixture_id: CanonicalId,
    venue_id: CanonicalId,
    observed_at: datetime,
) -> CandidateRecord | None:
    if not isinstance(payload, dict):
        return None
    hourly = payload.get("hourly")
    if not isinstance(hourly, dict):
        return None

    return {
        "fixture_id": fixture_id,
        "venue_id": venue_id,
        "observed_at": observed_at,
        "temperature_c": _matchday_average(hourly, "temperature_2m"),
        "wind_kph": _matchday_average(hourly, "wind_speed_10m"),
        "precipitation_mm": _matchday_average(hourly, "precipitation"),
        "humidity_pct": _matchday_average(hourly, "relative_humidity_2m"),
        "sources": (
            SourceRef(
                provider_id=raw.provider_id,
                provider_native_id=f"{fixture_id}-{venue_id}",
                retrieved_at=raw.fetched_at,
            ),
        ),
    }

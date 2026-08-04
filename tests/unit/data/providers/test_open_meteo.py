"""Tests for soccer_quant.data.providers.open_meteo.

Four things are under test: `fetch_raw` builds the right coordinates-and-
date URL and enforces the filtering constraints the endpoint cannot honour
(exactly two entity_ids, a single-day date_range); `parse` averages the
matchday-window hourly readings correctly, including the cases a real
payload actually contains (a short/misaligned hourly series, a reading
outside the matchday window); `observed_at` is dated to the fixture's own
date, not to whenever this system happened to poll; and a candidate
round-trips into a real `WeatherObservation`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime

import pytest

from soccer_quant.core.exceptions import ProviderParseError
from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.types import DateRange
from soccer_quant.data.providers.http import HttpResponse
from soccer_quant.data.providers.open_meteo import PROVIDER_ID, OpenMeteoProvider
from soccer_quant.data.providers.ports import DataProvider, DatasetType, FetchParams, RawBatch
from soccer_quant.data.schemas.observations import WeatherObservation

FETCHED_AT = datetime(2026, 8, 4, 10, 0, tzinfo=UTC)

_COUNTRY = "ENG"
FIXTURE_ID = derive_canonical_id(EntityType.FIXTURE, "Liverpool-Bournemouth-2025-08-15")
LIVERPOOL_ID = derive_canonical_id(EntityType.TEAM, "Liverpool", _COUNTRY)
UNKNOWN_TEAM_ID = derive_canonical_id(EntityType.TEAM, "Some Non-League Club", _COUNTRY)
MATCH_DATE = date(2025, 8, 15)


def hourly_payload(hours: list[int], *, value: float = 18.0) -> bytes:
    times = [f"2025-08-15T{hour:02d}:00" for hour in hours]
    return json.dumps(
        {
            "hourly": {
                "time": times,
                "temperature_2m": [value] * len(hours),
                "wind_speed_10m": [value] * len(hours),
                "precipitation": [value] * len(hours),
                "relative_humidity_2m": [value] * len(hours),
            }
        }
    ).encode("utf-8")


def raw_batch(
    payload: bytes,
    *,
    dataset: DatasetType = DatasetType.WEATHER,
    fixture_id: str | None = str(FIXTURE_ID),
    venue_id: str | None = "venue-abc",
    match_date: str | None = "2025-08-15",
) -> RawBatch:
    request_meta = {}
    if fixture_id:
        request_meta["fixture_id"] = fixture_id
    if venue_id:
        request_meta["venue_id"] = venue_id
    if match_date:
        request_meta["match_date"] = match_date
    return RawBatch(
        provider_id=PROVIDER_ID,
        dataset=dataset,
        fetched_at=FETCHED_AT,
        payload=payload,
        request_meta=request_meta,
    )


class FakeHttpClient:
    def __init__(self, response: HttpResponse) -> None:
        self._response = response
        self.calls: list[tuple[str, Mapping[str, str] | None]] = []

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        self.calls.append((url, params))
        return self._response


def http_response(content: bytes) -> HttpResponse:
    return HttpResponse(
        status_code=200,
        content=content,
        headers={},
        url="https://archive-api.open-meteo.com/v1/archive",
    )


class TestProviderAttributes:
    def test_it_satisfies_the_data_provider_protocol(self) -> None:
        provider: DataProvider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))

        assert isinstance(provider, DataProvider)

    def test_it_serves_weather_only(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))

        assert provider.supported_datasets == {DatasetType.WEATHER}

    def test_update_pattern_is_full_snapshot(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))

        assert provider.update_pattern(DatasetType.WEATHER) == "full_snapshot"

    def test_the_rate_limit_policy_is_conservative(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))

        policy = provider.rate_limit_policy(DatasetType.WEATHER)

        assert policy.max_requests == 1
        assert policy.per_seconds == 2.0

    def test_the_cache_policy_is_indefinite(self) -> None:
        # Unlike every other adapter's bounded TTL: a historical reading for
        # a date that has already happened never changes.
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))

        policy = provider.cache_policy(DatasetType.WEATHER)

        assert policy.cacheable is True
        assert policy.ttl_seconds is None


class TestFetchRaw:
    def test_it_downloads_the_requested_venues_matchday(self) -> None:
        client = FakeHttpClient(http_response(hourly_payload([15])))
        provider = OpenMeteoProvider(client)

        provider.fetch_raw(
            DatasetType.WEATHER,
            FetchParams(
                entity_ids=(FIXTURE_ID, LIVERPOOL_ID),
                date_range=DateRange(start=MATCH_DATE, end=MATCH_DATE),
            ),
        )

        url = client.calls[0][0]
        assert "latitude=53.4308" in url
        assert "longitude=-2.9608" in url
        assert "start_date=2025-08-15" in url
        assert "end_date=2025-08-15" in url

    def test_fixture_id_venue_id_and_match_date_are_preserved_in_request_meta(self) -> None:
        client = FakeHttpClient(http_response(hourly_payload([15])))
        provider = OpenMeteoProvider(client)

        batch = provider.fetch_raw(
            DatasetType.WEATHER,
            FetchParams(
                entity_ids=(FIXTURE_ID, LIVERPOOL_ID),
                date_range=DateRange(start=MATCH_DATE, end=MATCH_DATE),
            ),
        )

        assert batch.request_meta["fixture_id"] == str(FIXTURE_ID)
        assert batch.request_meta["match_date"] == "2025-08-15"
        assert "venue_id" in batch.request_meta

    def test_an_unsupported_dataset_is_rejected(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="does not serve"):
            provider.fetch_raw(
                DatasetType.MATCH_RESULTS,
                FetchParams(
                    entity_ids=(FIXTURE_ID, LIVERPOOL_ID),
                    date_range=DateRange(start=MATCH_DATE, end=MATCH_DATE),
                ),
            )

    def test_the_wrong_number_of_entity_ids_is_rejected(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="exactly two entity_ids"):
            provider.fetch_raw(
                DatasetType.WEATHER,
                FetchParams(
                    entity_ids=(FIXTURE_ID,), date_range=DateRange(start=MATCH_DATE, end=MATCH_DATE)
                ),
            )

    def test_a_missing_date_range_is_rejected(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="single-day date_range"):
            provider.fetch_raw(
                DatasetType.WEATHER, FetchParams(entity_ids=(FIXTURE_ID, LIVERPOOL_ID))
            )

    def test_a_multi_day_date_range_is_rejected(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="single-day date_range"):
            provider.fetch_raw(
                DatasetType.WEATHER,
                FetchParams(
                    entity_ids=(FIXTURE_ID, LIVERPOOL_ID),
                    date_range=DateRange(start=MATCH_DATE, end=date(2025, 8, 16)),
                ),
            )

    def test_an_unknown_team_is_rejected(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="no known venue coordinates"):
            provider.fetch_raw(
                DatasetType.WEATHER,
                FetchParams(
                    entity_ids=(FIXTURE_ID, UNKNOWN_TEAM_ID),
                    date_range=DateRange(start=MATCH_DATE, end=MATCH_DATE),
                ),
            )


class TestParseValidation:
    def test_an_unsupported_dataset_is_rejected(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(hourly_payload([15]), dataset=DatasetType.MATCH_RESULTS)

        with pytest.raises(ProviderParseError, match="does not know how to parse"):
            provider.parse(batch)

    def test_a_batch_missing_request_meta_is_rejected(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(hourly_payload([15]), fixture_id=None)

        with pytest.raises(ProviderParseError, match="fixture_id"):
            provider.parse(batch)

    def test_invalid_json_is_rejected(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(b"not json")

        with pytest.raises(ProviderParseError, match="JSON"):
            provider.parse(batch)

    def test_a_payload_without_an_hourly_block_is_rejected(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(json.dumps({"latitude": 53.4}).encode("utf-8"))

        with pytest.raises(ProviderParseError, match="hourly"):
            provider.parse(batch)


class TestParse:
    def test_matchday_hours_are_averaged(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(hourly_payload([12, 15, 18, 21], value=20.0))

        candidates = provider.parse(batch)

        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate["temperature_c"] == pytest.approx(20.0)
        assert candidate["wind_kph"] == pytest.approx(20.0)
        assert candidate["precipitation_mm"] == pytest.approx(20.0)
        assert candidate["humidity_pct"] == pytest.approx(20.0)

    def test_hours_outside_the_matchday_window_are_excluded(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        # Two overnight hours at 30.0 (should be excluded), two matchday
        # hours at 10.0 -- the average must reflect only the matchday hours.
        payload = json.dumps(
            {
                "hourly": {
                    "time": [
                        "2025-08-15T02:00",
                        "2025-08-15T03:00",
                        "2025-08-15T14:00",
                        "2025-08-15T16:00",
                    ],
                    "temperature_2m": [30.0, 30.0, 10.0, 10.0],
                    "wind_speed_10m": [30.0, 30.0, 10.0, 10.0],
                    "precipitation": [30.0, 30.0, 10.0, 10.0],
                    "relative_humidity_2m": [30.0, 30.0, 10.0, 10.0],
                }
            }
        ).encode("utf-8")
        batch = raw_batch(payload)

        candidate = provider.parse(batch)[0]

        assert candidate["temperature_c"] == pytest.approx(10.0)

    def test_observed_at_is_the_matchday_not_the_fetch_time(self) -> None:
        # FETCHED_AT is 2026-08-04, well after the fixture's own 2025-08-15
        # date -- observed_at must reflect the match, not the poll.
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(hourly_payload([15]))

        candidate = provider.parse(batch)[0]

        assert candidate["observed_at"].date() == date(2025, 8, 15)

    def test_an_empty_hourly_series_produces_none_readings(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(hourly_payload([]))

        candidate = provider.parse(batch)[0]

        assert candidate["temperature_c"] is None
        assert candidate["wind_kph"] is None

    def test_provenance_identifies_the_fixture_and_venue(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(hourly_payload([15]))

        sources = provider.parse(batch)[0]["sources"]

        assert len(sources) == 1
        assert sources[0].provider_id == PROVIDER_ID
        assert sources[0].provider_native_id == f"{FIXTURE_ID}-venue-abc"

    def test_a_field_with_the_wrong_shape_averages_to_none_without_affecting_others(self) -> None:
        # temperature_2m is not a list at all (a malformed/truncated
        # response) -- that field alone must average to None, the other
        # fields must be unaffected.
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        payload = json.dumps(
            {
                "hourly": {
                    "time": ["2025-08-15T15:00"],
                    "temperature_2m": "not-a-list",
                    "wind_speed_10m": [18.0],
                    "precipitation": [18.0],
                    "relative_humidity_2m": [18.0],
                }
            }
        ).encode("utf-8")
        batch = raw_batch(payload)

        candidate = provider.parse(batch)[0]

        assert candidate["temperature_c"] is None
        assert candidate["wind_kph"] == pytest.approx(18.0)

    def test_a_non_numeric_reading_at_a_matchday_hour_is_skipped(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        payload = json.dumps(
            {
                "hourly": {
                    "time": ["2025-08-15T15:00", "2025-08-15T16:00"],
                    "temperature_2m": [None, 20.0],
                    "wind_speed_10m": [None, 20.0],
                    "precipitation": [None, 20.0],
                    "relative_humidity_2m": [None, 20.0],
                }
            }
        ).encode("utf-8")
        batch = raw_batch(payload)

        candidate = provider.parse(batch)[0]

        assert candidate["temperature_c"] == pytest.approx(20.0)

    def test_a_malformed_timestamp_hour_is_skipped(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        payload = json.dumps(
            {
                "hourly": {
                    "time": ["2025-08-15TXX:00", "2025-08-15T16:00"],
                    "temperature_2m": [30.0, 20.0],
                    "wind_speed_10m": [30.0, 20.0],
                    "precipitation": [30.0, 20.0],
                    "relative_humidity_2m": [30.0, 20.0],
                }
            }
        ).encode("utf-8")
        batch = raw_batch(payload)

        candidate = provider.parse(batch)[0]

        assert candidate["temperature_c"] == pytest.approx(20.0)

    def test_a_non_dict_payload_is_rejected(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(json.dumps([1, 2, 3]).encode("utf-8"))

        with pytest.raises(ProviderParseError, match="hourly"):
            provider.parse(batch)

    def test_the_candidate_round_trips_into_a_real_weather_observation(self) -> None:
        provider = OpenMeteoProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(hourly_payload([15], value=18.5))
        candidate = provider.parse(batch)[0]

        observation = WeatherObservation(**candidate, ingested_at=datetime(2026, 8, 4, tzinfo=UTC))

        assert observation.fixture_id == FIXTURE_ID
        assert observation.temperature_c == pytest.approx(18.5)

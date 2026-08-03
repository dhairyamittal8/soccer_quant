"""Tests for soccer_quant.data.providers.fpl.

Three things are under test: `fetch_raw` fetches the one bulk endpoint and
rejects any attempt to filter it (the endpoint cannot honour one); `parse`
maps an `elements` entry into a `PlayerAvailability`-shaped candidate
correctly, including the cases a real payload actually contains (an
available player with no news, a team outside M3's scope, a missing
`news_added`); and a candidate round-trips into a real `PlayerAvailability`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime

import pytest

from soccer_quant.core.exceptions import ProviderParseError
from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.data.providers.fpl import PROVIDER_ID, FplProvider
from soccer_quant.data.providers.http import HttpResponse
from soccer_quant.data.providers.ports import DataProvider, DatasetType, FetchParams, RawBatch
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.observations import PlayerAvailability, PlayerAvailabilityStatus

FETCHED_AT = datetime(2026, 8, 4, 10, 0, tzinfo=UTC)

_COUNTRY = "ENG"
ARSENAL_ID = derive_canonical_id(EntityType.TEAM, "Arsenal", _COUNTRY)
SALIBA_ID = derive_canonical_id(EntityType.PLAYER, "William Saliba", date(2001, 3, 24), _COUNTRY)

_TEAMS = [{"id": 1, "name": "Arsenal"}, {"id": 99, "name": "Some Newly Promoted Club"}]


def element(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": 6,
        "first_name": "William",
        "second_name": "Saliba",
        "team": 1,
        "status": "i",
        "news": "Back injury - Unknown return date",
        "chance_of_playing_next_round": 0,
        "news_added": "2026-07-23T12:01:23.289376Z",
        "birth_date": "2001-03-24",
    }
    base.update(overrides)
    return base


def payload_bytes(
    elements: list[dict[str, object]], teams: list[dict[str, object]] = _TEAMS
) -> bytes:
    return json.dumps({"teams": teams, "elements": elements}).encode("utf-8")


def raw_batch(
    payload: bytes, *, dataset: DatasetType = DatasetType.PLAYER_AVAILABILITY
) -> RawBatch:
    return RawBatch(
        provider_id=PROVIDER_ID, dataset=dataset, fetched_at=FETCHED_AT, payload=payload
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
        url="https://fantasy.premierleague.com/api/bootstrap-static/",
    )


class TestProviderAttributes:
    def test_it_satisfies_the_data_provider_protocol(self) -> None:
        provider: DataProvider = FplProvider(FakeHttpClient(http_response(b"{}")))

        assert isinstance(provider, DataProvider)

    def test_it_serves_player_availability_only(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))

        assert provider.supported_datasets == {DatasetType.PLAYER_AVAILABILITY}

    def test_update_pattern_is_full_snapshot(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))

        assert provider.update_pattern(DatasetType.PLAYER_AVAILABILITY) == "full_snapshot"

    def test_the_rate_limit_policy_is_conservative(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))

        policy = provider.rate_limit_policy(DatasetType.PLAYER_AVAILABILITY)

        assert policy.max_requests == 1
        assert policy.per_seconds == 2.0

    def test_the_cache_policy_is_a_bounded_ttl_not_indefinite(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))

        policy = provider.cache_policy(DatasetType.PLAYER_AVAILABILITY)

        assert policy.cacheable is True
        assert policy.ttl_seconds == 900.0


class TestFetchRaw:
    def test_it_downloads_the_bulk_endpoint(self) -> None:
        client = FakeHttpClient(http_response(payload_bytes([])))
        provider = FplProvider(client)

        provider.fetch_raw(DatasetType.PLAYER_AVAILABILITY, FetchParams())

        assert client.calls == [("https://fantasy.premierleague.com/api/bootstrap-static/", None)]

    def test_an_unsupported_dataset_is_rejected(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="does not serve"):
            provider.fetch_raw(DatasetType.WEATHER, FetchParams())

    def test_an_entity_id_filter_is_rejected(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="cannot filter"):
            provider.fetch_raw(
                DatasetType.PLAYER_AVAILABILITY, FetchParams(entity_ids=(ARSENAL_ID,))
            )


class TestParseValidation:
    def test_an_unsupported_dataset_is_rejected(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([element()]), dataset=DatasetType.WEATHER)

        with pytest.raises(ProviderParseError, match="does not know how to parse"):
            provider.parse(batch)

    def test_invalid_json_is_rejected(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(b"not json")

        with pytest.raises(ProviderParseError, match="JSON"):
            provider.parse(batch)

    def test_a_payload_missing_teams_or_elements_is_rejected(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(json.dumps({"teams": []}).encode("utf-8"))

        with pytest.raises(ProviderParseError, match="teams"):
            provider.parse(batch)


class TestParse:
    def test_an_injured_player_produces_one_candidate(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([element()]))

        candidates = provider.parse(batch)

        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate["player_id"] == SALIBA_ID
        assert candidate["team_id"] == ARSENAL_ID
        assert candidate["status"] == PlayerAvailabilityStatus.INJURED
        assert candidate["reason"] == "Back injury - Unknown return date"
        assert candidate["chance_of_playing_pct"] == 0.0
        assert candidate["as_of"] == datetime(2026, 7, 23, 12, 1, 23, 289376, tzinfo=UTC)

    def test_an_available_player_is_skipped(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(
            payload_bytes([element(status="a", news="", chance_of_playing_next_round=None)])
        )

        assert provider.parse(batch) == []

    def test_a_doubtful_player_carries_a_chance_of_playing(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(
            payload_bytes(
                [
                    element(
                        status="d",
                        news="Knee injury - 75% chance of playing",
                        chance_of_playing_next_round=75,
                    )
                ]
            )
        )

        candidate = provider.parse(batch)[0]

        assert candidate["status"] == PlayerAvailabilityStatus.DOUBTFUL
        assert candidate["chance_of_playing_pct"] == 75.0

    def test_a_player_outside_m3_scope_is_skipped(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([element(team=99)]))

        assert provider.parse(batch) == []

    def test_a_missing_news_added_is_skipped(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([element(news_added=None)]))

        assert provider.parse(batch) == []

    def test_a_malformed_news_added_is_skipped(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([element(news_added="not-a-timestamp")]))

        assert provider.parse(batch) == []

    def test_a_non_dict_element_is_skipped(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(json.dumps({"teams": _TEAMS, "elements": ["not-a-dict"]}).encode("utf-8"))

        assert provider.parse(batch) == []

    def test_an_empty_name_is_skipped(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([element(second_name="")]))

        assert provider.parse(batch) == []

    def test_a_non_list_teams_value_resolves_no_teams(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(
            json.dumps({"teams": "not-a-list", "elements": [element()]}).encode("utf-8")
        )

        assert provider.parse(batch) == []

    def test_a_non_dict_team_entry_is_skipped(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        teams: list[dict[str, object]] = [{"id": 1, "name": "Arsenal"}, "not-a-dict"]  # type: ignore[list-item]
        batch = raw_batch(json.dumps({"teams": teams, "elements": [element()]}).encode("utf-8"))

        candidates = provider.parse(batch)

        assert len(candidates) == 1  # the malformed entry is skipped, not fatal

    def test_a_team_entry_missing_id_or_name_is_skipped(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        teams = [{"id": 1, "name": "Arsenal"}, {"id": "not-an-int", "name": "Chelsea"}]
        batch = raw_batch(json.dumps({"teams": teams, "elements": [element()]}).encode("utf-8"))

        candidates = provider.parse(batch)

        assert len(candidates) == 1

    def test_a_missing_birth_date_is_skipped(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([element(birth_date=None)]))

        assert provider.parse(batch) == []

    def test_a_malformed_birth_date_is_skipped(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([element(birth_date="not-a-date")]))

        assert provider.parse(batch) == []

    def test_an_unrecognised_status_code_is_skipped(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([element(status="x")]))

        assert provider.parse(batch) == []

    def test_provenance_identifies_the_player_and_status_instant(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([element()]))

        sources = provider.parse(batch)[0]["sources"]

        assert len(sources) == 1
        assert sources[0] == SourceRef(
            provider_id=PROVIDER_ID,
            provider_native_id="6-2026-07-23T12:01:23.289376+00:00",
            provider_native_name="William Saliba",
            retrieved_at=FETCHED_AT,
        )

    def test_the_candidate_round_trips_into_a_real_player_availability(self) -> None:
        provider = FplProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([element()]))
        candidate = provider.parse(batch)[0]

        availability = PlayerAvailability(**candidate, ingested_at=datetime(2026, 8, 4, tzinfo=UTC))

        assert availability.player_id == SALIBA_ID
        assert availability.team_id == ARSENAL_ID
        assert availability.status is PlayerAvailabilityStatus.INJURED

"""Tests for soccer_quant.data.providers.clubelo.

Three things are under test: `fetch_raw` builds the right per-club URL and
enforces the filtering constraints ClubElo's history endpoint cannot honour
(exactly one team, no since/date_range); `parse` maps a row into a
`TeamRating`-shaped candidate correctly, including the cases a real payload
actually contains (an incomplete row, a malformed date); and a candidate
round-trips into a real `TeamRating` once `ingested_at` is supplied.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from datetime import UTC, date, datetime

import pytest

from soccer_quant.core.exceptions import ProviderParseError
from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.data.providers.clubelo import PROVIDER_ID, RATING_SYSTEM, ClubEloProvider
from soccer_quant.data.providers.http import HttpResponse
from soccer_quant.data.providers.ports import DataProvider, DatasetType, FetchParams, RawBatch
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.observations import TeamRating

FETCHED_AT = datetime(2026, 8, 2, 10, 0, tzinfo=UTC)

ARSENAL_ID = derive_canonical_id(EntityType.TEAM, "Arsenal", "ENG")
UNKNOWN_TEAM_ID = derive_canonical_id(EntityType.TEAM, "Some Non-League Club", "ENG")

_COLUMNS = ["Rank", "Club", "Country", "Level", "Elo", "From", "To"]


def base_row(**overrides: str) -> dict[str, str]:
    row = {
        "Rank": "3",
        "Club": "Arsenal",
        "Country": "ENG",
        "Level": "1",
        "Elo": "1850.5",
        "From": "2025-08-16",
        "To": "2025-08-23",
    }
    row.update(overrides)
    return row


def csv_bytes(rows: list[dict[str, str]], *, columns: list[str] = _COLUMNS) -> bytes:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        writer.writerow({col: row.get(col, "") for col in columns})
    return buffer.getvalue().encode("utf-8")


def raw_batch(
    payload: bytes, *, dataset: DatasetType, team_id: str | None = str(ARSENAL_ID)
) -> RawBatch:
    request_meta = {"team_id": team_id} if team_id else {}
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
        status_code=200, content=content, headers={}, url="http://api.clubelo.com/Arsenal"
    )


class TestProviderAttributes:
    def test_it_satisfies_the_data_provider_protocol(self) -> None:
        provider: DataProvider = ClubEloProvider(FakeHttpClient(http_response(b"")))

        assert isinstance(provider, DataProvider)

    def test_it_serves_team_rating_only(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))

        assert provider.supported_datasets == {DatasetType.TEAM_RATING}

    def test_update_pattern_is_full_snapshot(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))

        assert provider.update_pattern(DatasetType.TEAM_RATING) == "full_snapshot"

    def test_the_rate_limit_policy_is_conservative(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))

        policy = provider.rate_limit_policy(DatasetType.TEAM_RATING)

        assert policy.max_requests == 1
        assert policy.per_seconds == 2.0

    def test_the_cache_policy_is_a_bounded_ttl_not_indefinite(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))

        policy = provider.cache_policy(DatasetType.TEAM_RATING)

        assert policy.cacheable is True
        assert policy.ttl_seconds == 3600.0


class TestFetchRaw:
    def test_it_downloads_the_requested_clubs_history(self) -> None:
        client = FakeHttpClient(http_response(csv_bytes([base_row()])))
        provider = ClubEloProvider(client)

        provider.fetch_raw(DatasetType.TEAM_RATING, FetchParams(entity_ids=(ARSENAL_ID,)))

        assert client.calls == [("http://api.clubelo.com/Arsenal", None)]

    def test_the_team_id_is_preserved_in_request_meta(self) -> None:
        client = FakeHttpClient(http_response(csv_bytes([base_row()])))
        provider = ClubEloProvider(client)

        batch = provider.fetch_raw(DatasetType.TEAM_RATING, FetchParams(entity_ids=(ARSENAL_ID,)))

        assert batch.request_meta["team_id"] == str(ARSENAL_ID)
        assert batch.provider_id == PROVIDER_ID
        assert batch.dataset is DatasetType.TEAM_RATING

    def test_an_unsupported_dataset_is_rejected(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))

        with pytest.raises(ValueError, match="does not serve"):
            provider.fetch_raw(DatasetType.WEATHER, FetchParams(entity_ids=(ARSENAL_ID,)))

    def test_no_entity_id_is_rejected(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))

        with pytest.raises(ValueError, match="exactly one team"):
            provider.fetch_raw(DatasetType.TEAM_RATING, FetchParams())

    def test_more_than_one_entity_id_is_rejected(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        other = derive_canonical_id(EntityType.TEAM, "Chelsea", "ENG")

        with pytest.raises(ValueError, match="exactly one team"):
            provider.fetch_raw(DatasetType.TEAM_RATING, FetchParams(entity_ids=(ARSENAL_ID, other)))

    def test_an_unknown_team_is_rejected(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))

        with pytest.raises(ValueError, match="no known ClubElo slug"):
            provider.fetch_raw(DatasetType.TEAM_RATING, FetchParams(entity_ids=(UNKNOWN_TEAM_ID,)))

    def test_a_since_watermark_is_rejected(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))

        with pytest.raises(ValueError, match="cannot filter"):
            provider.fetch_raw(
                DatasetType.TEAM_RATING, FetchParams(entity_ids=(ARSENAL_ID,), since=FETCHED_AT)
            )


class TestParseValidation:
    def test_a_batch_missing_its_team_id_is_rejected(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.TEAM_RATING, team_id=None)

        with pytest.raises(ProviderParseError, match="team_id"):
            provider.parse(batch)

    def test_an_unsupported_dataset_is_rejected(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.WEATHER)

        with pytest.raises(ProviderParseError, match="does not know how to parse"):
            provider.parse(batch)

    def test_an_empty_payload_is_rejected(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(b"", dataset=DatasetType.TEAM_RATING)

        with pytest.raises(ProviderParseError, match="empty payload"):
            provider.parse(batch)

    def test_a_non_utf8_payload_is_rejected(self) -> None:
        # ClubElo's own payload is plain ASCII/UTF-8; this proves a
        # transport-level corruption is reported rather than silently
        # producing garbled club names.
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(b"\xff\xfe\x00\x01", dataset=DatasetType.TEAM_RATING)

        with pytest.raises(ProviderParseError, match="UTF-8"):
            provider.parse(batch)

    def test_missing_required_columns_are_rejected(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        payload = b"Rank,Club\n3,Arsenal\n"
        batch = raw_batch(payload, dataset=DatasetType.TEAM_RATING)

        with pytest.raises(ProviderParseError, match="missing required columns"):
            provider.parse(batch)


class TestParse:
    def test_a_complete_row_produces_one_candidate(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.TEAM_RATING)

        candidates = provider.parse(batch)

        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate["team_id"] == ARSENAL_ID
        assert candidate["rating_system"] == RATING_SYSTEM
        assert candidate["as_of"] == date(2025, 8, 16)
        assert candidate["rating"] == "1850.5"

    def test_multiple_rows_produce_one_candidate_each(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        rows = [
            base_row(Elo="1850.5", From="2025-08-16", To="2025-08-23"),
            base_row(Elo="1862.1", From="2025-08-23", To="2025-08-30"),
        ]
        batch = raw_batch(csv_bytes(rows), dataset=DatasetType.TEAM_RATING)

        candidates = provider.parse(batch)

        assert [c["as_of"] for c in candidates] == [date(2025, 8, 16), date(2025, 8, 23)]

    def test_a_row_missing_elo_is_skipped(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        row = base_row(Elo="")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.TEAM_RATING)

        assert provider.parse(batch) == []

    def test_a_row_missing_from_is_skipped(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        row = base_row(From="")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.TEAM_RATING)

        assert provider.parse(batch) == []

    def test_an_unparseable_date_is_skipped_without_raising(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        row = base_row(From="not-a-date")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.TEAM_RATING)

        assert provider.parse(batch) == []

    def test_provenance_identifies_the_source_row(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.TEAM_RATING)

        sources = provider.parse(batch)[0]["sources"]

        assert len(sources) == 1
        assert sources[0] == SourceRef(
            provider_id=PROVIDER_ID,
            provider_native_id="Arsenal-2025-08-16",
            provider_native_name="Arsenal",
            retrieved_at=FETCHED_AT,
        )

    def test_the_candidate_round_trips_into_a_real_team_rating(self) -> None:
        provider = ClubEloProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.TEAM_RATING)
        candidate = provider.parse(batch)[0]

        rating = TeamRating(**candidate, ingested_at=datetime(2026, 8, 3, tzinfo=UTC))

        assert rating.team_id == ARSENAL_ID
        assert rating.rating_system == RATING_SYSTEM
        assert rating.as_of == date(2025, 8, 16)
        assert rating.rating == 1850.5

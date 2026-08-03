"""Tests for soccer_quant.data.providers.understat.

Four things are under test: `fetch_raw` builds the right per-team-season
URL (with the required `X-Requested-With` header) and enforces the
filtering constraints the endpoint cannot honour (exactly one team, no
since/date_range, a season label); `parse` maps a `dates` entry into a
`MatchTeamStats`-shaped candidate correctly, including the cases a real
payload actually contains (a not-yet-played fixture, an opponent outside
M3's scope); a candidate round-trips into a real `MatchTeamStats`; and the
derived `fixture_id` agrees with `football_data_co_uk.py`'s own derivation
for the same match, which is the whole point of both adapters sharing one
natural-key formula.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime

import pytest

from soccer_quant.core.exceptions import ProviderParseError
from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.data.providers.http import HttpResponse
from soccer_quant.data.providers.ports import DataProvider, DatasetType, FetchParams, RawBatch
from soccer_quant.data.providers.understat import PROVIDER_ID, UnderstatProvider
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.observations import MatchTeamStats

FETCHED_AT = datetime(2026, 8, 3, 10, 0, tzinfo=UTC)

_COUNTRY = "ENG"
MAN_UNITED_ID = derive_canonical_id(EntityType.TEAM, "Man United", _COUNTRY)
WOLVES_ID = derive_canonical_id(EntityType.TEAM, "Wolves", _COUNTRY)
UNKNOWN_TEAM_ID = derive_canonical_id(EntityType.TEAM, "Some Non-League Club", _COUNTRY)

_COMPETITION_ID = derive_canonical_id(EntityType.COMPETITION, "Premier League", _COUNTRY)


def dates_entry(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "id": "22284",
        "isResult": True,
        "side": "h",
        "h": {"id": "89", "title": "Manchester United", "short_title": "MUN"},
        "a": {"id": "229", "title": "Wolverhampton Wanderers", "short_title": "WOL"},
        "goals": {"h": "1", "a": "0"},
        "xG": {"h": "1.97087", "a": "1.72228"},
        "datetime": "2023-08-14 19:00:00",
        "forecast": {"w": 0.44, "d": 0.21, "l": 0.34},
        "result": "w",
    }
    entry.update(overrides)
    return entry


def payload_bytes(entries: list[dict[str, object]]) -> bytes:
    return json.dumps({"dates": entries, "statistics": {}, "players": []}).encode("utf-8")


def raw_batch(
    payload: bytes,
    *,
    dataset: DatasetType = DatasetType.TEAM_MATCH_STATS,
    team_id: str | None = str(MAN_UNITED_ID),
    season_label: str | None = "2023-2024",
) -> RawBatch:
    request_meta = {}
    if team_id:
        request_meta["team_id"] = team_id
    if season_label:
        request_meta["season_label"] = season_label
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
        self.calls: list[tuple[str, Mapping[str, str] | None, Mapping[str, str] | None]] = []

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        self.calls.append((url, params, headers))
        return self._response


def http_response(content: bytes) -> HttpResponse:
    return HttpResponse(
        status_code=200,
        content=content,
        headers={},
        url="https://understat.com/getTeamData/Manchester United/2023",
    )


class TestProviderAttributes:
    def test_it_satisfies_the_data_provider_protocol(self) -> None:
        provider: DataProvider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        assert isinstance(provider, DataProvider)

    def test_it_serves_team_match_stats_only(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        assert provider.supported_datasets == {DatasetType.TEAM_MATCH_STATS}

    def test_update_pattern_is_full_snapshot(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        assert provider.update_pattern(DatasetType.TEAM_MATCH_STATS) == "full_snapshot"

    def test_the_rate_limit_policy_is_conservative(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        policy = provider.rate_limit_policy(DatasetType.TEAM_MATCH_STATS)

        assert policy.max_requests == 1
        assert policy.per_seconds == 2.0

    def test_the_cache_policy_is_a_bounded_ttl_not_indefinite(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        policy = provider.cache_policy(DatasetType.TEAM_MATCH_STATS)

        assert policy.cacheable is True
        assert policy.ttl_seconds == 3600.0


class TestFetchRaw:
    def test_it_downloads_the_requested_team_seasons_matches(self) -> None:
        client = FakeHttpClient(http_response(payload_bytes([])))
        provider = UnderstatProvider(client)

        provider.fetch_raw(
            DatasetType.TEAM_MATCH_STATS,
            FetchParams(entity_ids=(MAN_UNITED_ID,), season_label="2023-2024"),
        )

        assert client.calls == [
            (
                "https://understat.com/getTeamData/Manchester%20United/2023",
                None,
                {"X-Requested-With": "XMLHttpRequest"},
            )
        ]

    def test_team_id_and_season_label_are_preserved_in_request_meta(self) -> None:
        client = FakeHttpClient(http_response(payload_bytes([])))
        provider = UnderstatProvider(client)

        batch = provider.fetch_raw(
            DatasetType.TEAM_MATCH_STATS,
            FetchParams(entity_ids=(MAN_UNITED_ID,), season_label="2023-2024"),
        )

        assert batch.request_meta["team_id"] == str(MAN_UNITED_ID)
        assert batch.request_meta["season_label"] == "2023-2024"
        assert batch.provider_id == PROVIDER_ID
        assert batch.dataset is DatasetType.TEAM_MATCH_STATS

    def test_an_unsupported_dataset_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="does not serve"):
            provider.fetch_raw(
                DatasetType.WEATHER,
                FetchParams(entity_ids=(MAN_UNITED_ID,), season_label="2023-2024"),
            )

    def test_no_entity_id_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="exactly one team"):
            provider.fetch_raw(DatasetType.TEAM_MATCH_STATS, FetchParams(season_label="2023-2024"))

    def test_more_than_one_entity_id_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="exactly one team"):
            provider.fetch_raw(
                DatasetType.TEAM_MATCH_STATS,
                FetchParams(entity_ids=(MAN_UNITED_ID, WOLVES_ID), season_label="2023-2024"),
            )

    def test_an_unknown_team_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="no known team name"):
            provider.fetch_raw(
                DatasetType.TEAM_MATCH_STATS,
                FetchParams(entity_ids=(UNKNOWN_TEAM_ID,), season_label="2023-2024"),
            )

    def test_a_missing_season_label_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="season_label"):
            provider.fetch_raw(
                DatasetType.TEAM_MATCH_STATS, FetchParams(entity_ids=(MAN_UNITED_ID,))
            )

    def test_a_since_watermark_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="cannot filter"):
            provider.fetch_raw(
                DatasetType.TEAM_MATCH_STATS,
                FetchParams(
                    entity_ids=(MAN_UNITED_ID,), season_label="2023-2024", since=FETCHED_AT
                ),
            )

    def test_a_malformed_season_label_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="split-year season label"):
            provider.fetch_raw(
                DatasetType.TEAM_MATCH_STATS,
                FetchParams(entity_ids=(MAN_UNITED_ID,), season_label="2023"),
            )

    def test_non_consecutive_season_years_are_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))

        with pytest.raises(ValueError, match="consecutive"):
            provider.fetch_raw(
                DatasetType.TEAM_MATCH_STATS,
                FetchParams(entity_ids=(MAN_UNITED_ID,), season_label="2023-2025"),
            )


class TestParseValidation:
    def test_a_batch_missing_its_team_id_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([dates_entry()]), team_id=None)

        with pytest.raises(ProviderParseError, match="team_id"):
            provider.parse(batch)

    def test_a_batch_missing_its_season_label_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([dates_entry()]), season_label=None)

        with pytest.raises(ProviderParseError, match="season_label"):
            provider.parse(batch)

    def test_an_unsupported_dataset_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([dates_entry()]), dataset=DatasetType.WEATHER)

        with pytest.raises(ProviderParseError, match="does not know how to parse"):
            provider.parse(batch)

    def test_invalid_json_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(b"not json")

        with pytest.raises(ProviderParseError, match="JSON"):
            provider.parse(batch)

    def test_a_payload_without_a_dates_key_is_rejected(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(json.dumps({"statistics": {}}).encode("utf-8"))

        with pytest.raises(ProviderParseError, match="dates"):
            provider.parse(batch)


class TestParse:
    def test_a_finished_home_match_produces_one_candidate(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([dates_entry()]))

        candidates = provider.parse(batch)

        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate["team_id"] == MAN_UNITED_ID
        assert candidate["is_home"] is True
        assert candidate["expected_goals"] == "1.97087"
        assert candidate["expected_goals_against"] == "1.72228"
        assert candidate["kickoff_utc"] == datetime(2023, 8, 14, 19, 0, tzinfo=UTC)

    def test_a_finished_away_match_is_oriented_correctly(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        entry = dates_entry(
            side="a",
            h={"id": "229", "title": "Wolverhampton Wanderers", "short_title": "WOL"},
            a={"id": "89", "title": "Manchester United", "short_title": "MUN"},
            xG={"h": "0.8", "a": "2.1"},
        )
        batch = raw_batch(payload_bytes([entry]))

        candidates = provider.parse(batch)

        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate["is_home"] is False
        # The queried team (Man United) is now side "a": its own xG is the
        # "a" figure, and what it faces is the "h" figure.
        assert candidate["expected_goals"] == "2.1"
        assert candidate["expected_goals_against"] == "0.8"

    def test_a_fixture_not_yet_played_is_skipped(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        entry = dates_entry(isResult=False, goals={"h": "0", "a": "0"}, xG={"h": "0", "a": "0"})
        batch = raw_batch(payload_bytes([entry]))

        assert provider.parse(batch) == []

    def test_an_opponent_outside_m3_scope_is_skipped(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        entry = dates_entry(
            a={"id": "999", "title": "Some Championship Club", "short_title": "SCC"}
        )
        batch = raw_batch(payload_bytes([entry]))

        assert provider.parse(batch) == []

    def test_an_unparseable_datetime_is_skipped(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        entry = dates_entry(datetime="not-a-datetime")
        batch = raw_batch(payload_bytes([entry]))

        assert provider.parse(batch) == []

    def test_a_missing_datetime_is_skipped(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        entry = dates_entry(datetime=None)
        batch = raw_batch(payload_bytes([entry]))

        assert provider.parse(batch) == []

    def test_an_unrecognised_side_is_skipped(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        entry = dates_entry(side="x")
        batch = raw_batch(payload_bytes([entry]))

        assert provider.parse(batch) == []

    def test_a_malformed_team_info_is_skipped(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        entry = dates_entry(h="not-a-dict")
        batch = raw_batch(payload_bytes([entry]))

        assert provider.parse(batch) == []

    def test_an_empty_team_title_is_skipped(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        entry = dates_entry(a={"id": "229", "title": "", "short_title": "WOL"})
        batch = raw_batch(payload_bytes([entry]))

        assert provider.parse(batch) == []

    def test_a_malformed_xg_field_is_skipped(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        entry = dates_entry(xG="not-a-dict")
        batch = raw_batch(payload_bytes([entry]))

        assert provider.parse(batch) == []

    def test_missing_xg_data_is_skipped(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        entry = dates_entry(xG={})
        batch = raw_batch(payload_bytes([entry]))

        assert provider.parse(batch) == []

    def test_multiple_entries_produce_one_candidate_each(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        entries = [
            dates_entry(id="1", datetime="2023-08-14 19:00:00"),
            dates_entry(id="2", datetime="2023-08-21 14:00:00"),
        ]
        batch = raw_batch(payload_bytes(entries))

        candidates = provider.parse(batch)

        assert len(candidates) == 2

    def test_provenance_identifies_the_source_match(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([dates_entry()]))

        sources = provider.parse(batch)[0]["sources"]

        assert len(sources) == 1
        assert sources[0] == SourceRef(
            provider_id=PROVIDER_ID,
            provider_native_id=f"22284-{MAN_UNITED_ID}",
            provider_native_name="Manchester United vs Wolverhampton Wanderers",
            retrieved_at=FETCHED_AT,
        )

    def test_the_candidate_round_trips_into_a_real_match_team_stats(self) -> None:
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([dates_entry()]))
        candidate = provider.parse(batch)[0]

        stats = MatchTeamStats(**candidate, ingested_at=datetime(2026, 8, 3, tzinfo=UTC))

        assert stats.team_id == MAN_UNITED_ID
        assert stats.is_home is True
        assert stats.expected_goals == pytest.approx(1.97087)
        assert stats.expected_goals_against == pytest.approx(1.72228)

    def test_the_derived_fixture_id_matches_football_data_co_uks_own_derivation(self) -> None:
        # The whole point of both adapters sharing one natural-key formula:
        # an Understat MatchTeamStats row and a football-data.co.uk
        # MatchResult for the same match must reference the same fixture_id
        # with no crosswalk step.
        provider = UnderstatProvider(FakeHttpClient(http_response(b"{}")))
        batch = raw_batch(payload_bytes([dates_entry()]))
        candidate = provider.parse(batch)[0]

        season_id = derive_canonical_id(EntityType.SEASON, _COMPETITION_ID, "2023-2024")
        expected_fixture_id = derive_canonical_id(
            EntityType.FIXTURE,
            _COMPETITION_ID,
            season_id,
            MAN_UNITED_ID,
            WOLVES_ID,
            date(2023, 8, 14),
        )
        assert candidate["fixture_id"] == expected_fixture_id

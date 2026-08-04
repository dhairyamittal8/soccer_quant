"""Tests for soccer_quant.data.providers.football_data_co_uk.

Three things are under test: `fetch_raw` builds the right URL and enforces
the filtering constraints football-data.co.uk cannot honour; `parse` maps a
row into `MatchResult`/`OddsQuote`-shaped candidates correctly, including the
cases a real archive actually contains (unplayed fixtures, missing `Time`,
inconsistent `FTR`, non-UTF-8 bytes); and candidates for the same row agree
on `fixture_id` across both datasets, and round-trip into real canonical
records once `ingested_at` is supplied.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from soccer_quant.core.exceptions import ProviderParseError
from soccer_quant.core.identifiers import EntityType
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.types import MatchStatus
from soccer_quant.data.providers.football_data_co_uk import PROVIDER_ID, FootballDataCoUkProvider
from soccer_quant.data.providers.http import HttpResponse
from soccer_quant.data.providers.ports import DataProvider, DatasetType, FetchParams, RawBatch
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.observations import RefereeMatchStats
from soccer_quant.data.schemas.odds import OddsQuote

FETCHED_AT = datetime(2026, 8, 2, 10, 0, tzinfo=UTC)
SEASON_LABEL = "2025-2026"

_COLUMNS = [
    "Div",
    "Date",
    "Time",
    "HomeTeam",
    "AwayTeam",
    "FTHG",
    "FTAG",
    "FTR",
    "HTHG",
    "HTAG",
    "HTR",
    "Referee",
    "HY",
    "AY",
    "HR",
    "AR",
    "HF",
    "AF",
    "B365H",
    "B365D",
    "B365A",
    "BWH",
    "BWD",
    "BWA",
    "MaxH",
    "MaxD",
    "MaxA",
    "AvgH",
    "AvgD",
    "AvgA",
]


def base_row(**overrides: str) -> dict[str, str]:
    row = {
        "Div": "E0",
        "Date": "16/08/2025",
        "Time": "15:00",
        "HomeTeam": "Arsenal",
        "AwayTeam": "Chelsea",
        "FTHG": "2",
        "FTAG": "1",
        "FTR": "H",
        "HTHG": "1",
        "HTAG": "0",
        "HTR": "H",
        "Referee": "Michael Oliver",
        "HY": "1",
        "AY": "2",
        "HR": "0",
        "AR": "0",
        "HF": "9",
        "AF": "11",
        "B365H": "1.85",
        "B365D": "3.60",
        "B365A": "4.20",
        "BWH": "1.83",
        "BWD": "3.55",
        "BWA": "4.10",
        "MaxH": "1.90",
        "MaxD": "3.70",
        "MaxA": "4.30",
        "AvgH": "1.86",
        "AvgD": "3.62",
        "AvgA": "4.15",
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
    payload: bytes,
    *,
    dataset: DatasetType,
    season_label: str | None = SEASON_LABEL,
) -> RawBatch:
    request_meta = {"season_label": season_label} if season_label else {}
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
        url="https://www.football-data.co.uk/mmz4281/2526/E0.csv",
    )


class TestProviderAttributes:
    def test_it_satisfies_the_data_provider_protocol(self) -> None:
        provider: DataProvider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))

        assert isinstance(provider, DataProvider)

    def test_it_serves_results_odds_and_referee_stats(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))

        assert provider.supported_datasets == {
            DatasetType.MATCH_RESULTS,
            DatasetType.MATCH_ODDS_HISTORICAL,
            DatasetType.REFEREE_MATCH_STATS,
        }

    def test_update_pattern_is_full_snapshot_for_every_dataset(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))

        assert provider.update_pattern(DatasetType.MATCH_RESULTS).value == "full_snapshot"
        assert provider.update_pattern(DatasetType.MATCH_ODDS_HISTORICAL).value == "full_snapshot"
        assert provider.update_pattern(DatasetType.REFEREE_MATCH_STATS).value == "full_snapshot"

    def test_the_rate_limit_policy_is_conservative(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))

        policy = provider.rate_limit_policy(DatasetType.MATCH_RESULTS)

        assert policy.max_requests == 1
        assert policy.per_seconds == 2.0

    def test_the_cache_policy_is_a_bounded_ttl_not_indefinite(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))

        policy = provider.cache_policy(DatasetType.MATCH_RESULTS)

        assert policy.cacheable is True
        assert policy.ttl_seconds == 3600.0


class TestFetchRaw:
    def test_it_downloads_the_season_file_for_the_requested_season(self) -> None:
        client = FakeHttpClient(http_response(csv_bytes([base_row()])))
        provider = FootballDataCoUkProvider(client)

        provider.fetch_raw(DatasetType.MATCH_RESULTS, FetchParams(season_label=SEASON_LABEL))

        assert client.calls == [("https://www.football-data.co.uk/mmz4281/2526/E0.csv", None)]

    def test_the_season_label_is_preserved_in_request_meta(self) -> None:
        client = FakeHttpClient(http_response(csv_bytes([base_row()])))
        provider = FootballDataCoUkProvider(client)

        batch = provider.fetch_raw(
            DatasetType.MATCH_RESULTS, FetchParams(season_label=SEASON_LABEL)
        )

        assert batch.request_meta["season_label"] == SEASON_LABEL
        assert batch.provider_id == PROVIDER_ID
        assert batch.dataset is DatasetType.MATCH_RESULTS

    def test_an_unsupported_dataset_is_rejected(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))

        with pytest.raises(ValueError, match="does not serve"):
            provider.fetch_raw(DatasetType.WEATHER, FetchParams(season_label=SEASON_LABEL))

    def test_a_missing_season_label_is_rejected(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))

        with pytest.raises(ValueError, match="season_label"):
            provider.fetch_raw(DatasetType.MATCH_RESULTS, FetchParams())

    def test_a_malformed_season_label_is_rejected(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))

        with pytest.raises(ValueError, match="split-year season label"):
            provider.fetch_raw(DatasetType.MATCH_RESULTS, FetchParams(season_label="2025"))

    def test_non_consecutive_season_years_are_rejected(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))

        with pytest.raises(ValueError, match="consecutive"):
            provider.fetch_raw(DatasetType.MATCH_RESULTS, FetchParams(season_label="2025-2027"))

    def test_a_since_watermark_is_rejected(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))

        with pytest.raises(ValueError, match="cannot filter"):
            provider.fetch_raw(
                DatasetType.MATCH_RESULTS,
                FetchParams(season_label=SEASON_LABEL, since=FETCHED_AT),
            )


class TestParseValidation:
    def test_a_batch_missing_its_season_label_is_rejected(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(
            csv_bytes([base_row()]), dataset=DatasetType.MATCH_RESULTS, season_label=None
        )

        with pytest.raises(ProviderParseError, match="season_label"):
            provider.parse(batch)

    def test_an_unsupported_dataset_is_rejected(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.WEATHER)

        with pytest.raises(ProviderParseError, match="does not know how to parse"):
            provider.parse(batch)

    def test_an_empty_payload_is_rejected(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(b"", dataset=DatasetType.MATCH_RESULTS)

        with pytest.raises(ProviderParseError, match="empty payload"):
            provider.parse(batch)

    def test_missing_required_columns_are_rejected(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        payload = b"Div,HomeTeam\nE0,Arsenal\n"
        batch = raw_batch(payload, dataset=DatasetType.MATCH_RESULTS)

        with pytest.raises(ProviderParseError, match="missing required columns"):
            provider.parse(batch)


class TestParseMatchResults:
    def test_a_finished_match_produces_one_candidate(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.MATCH_RESULTS)

        candidates = provider.parse(batch)

        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate["status"] is MatchStatus.FINISHED
        assert candidate["full_time"] == {"home": "2", "away": "1"}
        assert candidate["half_time"] == {"home": "1", "away": "0"}

    def test_kickoff_is_converted_from_british_summer_time_to_utc(self) -> None:
        # 16 Aug is within BST (UTC+1): a 15:00 local kickoff is 14:00 UTC.
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.MATCH_RESULTS)

        candidates = provider.parse(batch)

        assert candidates[0]["kickoff_utc"] == datetime(2025, 8, 16, 14, 0, tzinfo=UTC)

    def test_kickoff_is_not_shifted_in_winter_gmt(self) -> None:
        # 13 Dec is GMT (UTC+0): a 15:00 local kickoff is 15:00 UTC.
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(Date="13/12/2025", HomeTeam="Man City", AwayTeam="Newcastle")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_RESULTS)

        candidates = provider.parse(batch)

        assert candidates[0]["kickoff_utc"] == datetime(2025, 12, 13, 15, 0, tzinfo=UTC)

    def test_a_missing_time_column_falls_back_to_the_midday_placeholder(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(Time="", HomeTeam="Man City", AwayTeam="Newcastle")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_RESULTS)

        candidates = provider.parse(batch)

        assert len(candidates) == 1
        # GMT/BST-independent: only the date is asserted, since the
        # placeholder time carries no real information about kickoff.
        assert candidates[0]["kickoff_utc"].date().isoformat() == "2025-08-16"

    def test_an_unplayed_fixture_produces_no_result_candidate(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(FTHG="", FTAG="", FTR="", HTHG="", HTAG="", HTR="")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_RESULTS)

        assert provider.parse(batch) == []

    def test_a_scoreline_contradicting_ftr_is_skipped(self) -> None:
        # Home scored 3, away scored 1 -- FTR must be "H", not "A".
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(FTHG="3", FTAG="1", FTR="A")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_RESULTS)

        assert provider.parse(batch) == []

    def test_a_malformed_time_falls_back_to_the_midday_placeholder(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(Time="not-a-time")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_RESULTS)

        candidates = provider.parse(batch)

        assert len(candidates) == 1
        assert candidates[0]["kickoff_utc"].date().isoformat() == "2025-08-16"

    def test_a_played_match_missing_a_half_time_score_omits_half_time(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(HTHG="", HTAG="")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_RESULTS)

        candidates = provider.parse(batch)

        assert "half_time" not in candidates[0]

    def test_a_non_numeric_scoreline_does_not_block_the_ftr_cross_check(self) -> None:
        # A garbled scoreline can't be judged against FTR, so the row is
        # still emitted -- the bad value is validation's problem, not
        # identity's.
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(FTHG="abc", FTAG="1", FTR="H")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_RESULTS)

        candidates = provider.parse(batch)

        assert len(candidates) == 1
        assert candidates[0]["full_time"] == {"home": "abc", "away": "1"}

    def test_an_unparseable_date_is_skipped_without_raising(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(Date="not-a-date")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_RESULTS)

        assert provider.parse(batch) == []

    def test_a_non_premier_league_row_is_skipped(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(Div="E1", HomeTeam="Leeds", AwayTeam="Norwich")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_RESULTS)

        assert provider.parse(batch) == []

    def test_a_team_playing_itself_is_skipped(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(AwayTeam="Arsenal")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_RESULTS)

        assert provider.parse(batch) == []

    def test_provenance_identifies_the_source_row(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.MATCH_RESULTS)

        sources = provider.parse(batch)[0]["sources"]

        assert len(sources) == 1
        assert sources[0] == SourceRef(
            provider_id=PROVIDER_ID,
            provider_native_id="E0-2025-08-16-Arsenal-Chelsea",
            provider_native_name="Arsenal vs Chelsea",
            retrieved_at=FETCHED_AT,
        )

    def test_non_utf8_bytes_are_decoded_via_the_cp1252_fallback(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(HomeTeam="Café FC")
        payload = csv_bytes([row]).decode("utf-8").encode("cp1252")
        batch = raw_batch(payload, dataset=DatasetType.MATCH_RESULTS)

        candidates = provider.parse(batch)

        assert len(candidates) == 1

    def test_the_candidate_round_trips_into_a_real_match_result(
        self, ingested_at: datetime
    ) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.MATCH_RESULTS)
        candidate = provider.parse(batch)[0]

        result = MatchResult(**candidate, ingested_at=ingested_at)

        assert result.full_time.home == 2
        assert result.full_time.away == 1
        assert result.status is MatchStatus.FINISHED


class TestParseHistoricalOdds:
    def test_a_row_produces_one_candidate_per_bookmaker_per_selection(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.MATCH_ODDS_HISTORICAL)

        candidates = provider.parse(batch)

        # B365 and BW are both fully populated on the base row: 2 books x 3
        # selections.
        assert len(candidates) == 6
        assert {c["bookmaker"] for c in candidates} == {"Bet365", "Bet&Win"}

    def test_max_and_avg_columns_never_become_bookmaker_quotes(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.MATCH_ODDS_HISTORICAL)

        candidates = provider.parse(batch)

        assert all(c["bookmaker"] not in ("Max", "Avg") for c in candidates)

    def test_a_bookmaker_blank_across_a_whole_row_contributes_no_candidates(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(HomeTeam="Aston Villa", AwayTeam="Brentford", BWH="", BWD="", BWA="")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_ODDS_HISTORICAL)

        candidates = provider.parse(batch)

        assert len(candidates) == 3
        assert {c["bookmaker"] for c in candidates} == {"Bet365"}

    def test_the_runner_carries_the_correct_selection_per_column_suffix(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.MATCH_ODDS_HISTORICAL)

        candidates = provider.parse(batch)

        bet365 = {
            c["runner"].selection: c["price"] for c in candidates if c["bookmaker"] == "Bet365"
        }
        assert bet365 == {
            MatchWinnerSelection.HOME: "1.85",
            MatchWinnerSelection.DRAW: "3.60",
            MatchWinnerSelection.AWAY: "4.20",
        }
        assert all(isinstance(c["runner"], MatchWinnerRunner) for c in candidates)

    def test_odds_are_produced_even_for_an_unplayed_fixture(self) -> None:
        # Odds and results are independent facts about the same fixture; a
        # future match with no result yet can still have quoted odds.
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(FTHG="", FTAG="", FTR="", HTHG="", HTAG="", HTR="")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_ODDS_HISTORICAL)

        assert len(provider.parse(batch)) == 6

    def test_fixture_id_agrees_with_the_match_result_candidate_for_the_same_row(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        payload = csv_bytes([base_row()])
        results = provider.parse(raw_batch(payload, dataset=DatasetType.MATCH_RESULTS))
        odds = provider.parse(raw_batch(payload, dataset=DatasetType.MATCH_ODDS_HISTORICAL))

        assert results[0]["fixture_id"].startswith(f"{EntityType.FIXTURE.value}-")
        assert all(c["fixture_id"] == results[0]["fixture_id"] for c in odds)

    def test_the_candidate_round_trips_into_a_real_odds_quote(self, ingested_at: datetime) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.MATCH_ODDS_HISTORICAL)
        candidate = provider.parse(batch)[0]

        quote = OddsQuote(**candidate, ingested_at=ingested_at)

        assert quote.bookmaker == "Bet365"
        assert quote.price > 1

    def test_a_non_numeric_price_is_left_for_validation_to_reject(
        self, ingested_at: datetime
    ) -> None:
        # parse() does not judge value plausibility -- only identity. A
        # garbled price should reach the validation layer, not vanish here.
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(B365H="garbled")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.MATCH_ODDS_HISTORICAL)
        candidate = next(c for c in provider.parse(batch) if c["bookmaker"] == "Bet365")

        with pytest.raises(ValidationError):
            OddsQuote(**candidate, ingested_at=ingested_at)


class TestParseRefereeMatchStats:
    def test_a_row_with_a_referee_produces_one_candidate(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.REFEREE_MATCH_STATS)

        candidates = provider.parse(batch)

        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate["referee_name"] == "Michael Oliver"
        assert candidate["home_yellow_cards"] == "1"
        assert candidate["away_yellow_cards"] == "2"
        assert candidate["home_red_cards"] == "0"
        assert candidate["away_red_cards"] == "0"
        assert candidate["home_fouls"] == "9"
        assert candidate["away_fouls"] == "11"

    def test_a_row_missing_a_referee_produces_no_candidate(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(Referee="")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.REFEREE_MATCH_STATS)

        assert provider.parse(batch) == []

    def test_missing_card_and_foul_columns_are_omitted_not_defaulted(self) -> None:
        # A missing column must not become a fabricated zero -- the
        # candidate should simply not carry that key, leaving the schema's
        # own `None` default to apply.
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(HY="", AY="", HR="", AR="", HF="", AF="")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.REFEREE_MATCH_STATS)

        candidate = provider.parse(batch)[0]

        assert "home_yellow_cards" not in candidate
        assert "away_yellow_cards" not in candidate
        assert "home_red_cards" not in candidate
        assert "away_red_cards" not in candidate
        assert "home_fouls" not in candidate
        assert "away_fouls" not in candidate

    def test_referee_stats_are_produced_even_for_an_unplayed_fixture(self) -> None:
        # Officiating assignment and result are independent facts about the
        # same fixture -- a referee is named before kickoff.
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        row = base_row(FTHG="", FTAG="", FTR="", HTHG="", HTAG="", HTR="")
        batch = raw_batch(csv_bytes([row]), dataset=DatasetType.REFEREE_MATCH_STATS)

        assert len(provider.parse(batch)) == 1

    def test_fixture_id_agrees_with_the_match_result_candidate_for_the_same_row(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        payload = csv_bytes([base_row()])
        results = provider.parse(raw_batch(payload, dataset=DatasetType.MATCH_RESULTS))
        referee_stats = provider.parse(raw_batch(payload, dataset=DatasetType.REFEREE_MATCH_STATS))

        assert referee_stats[0]["fixture_id"] == results[0]["fixture_id"]

    def test_referee_id_is_derived_deterministically_from_the_name(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        payload = csv_bytes([base_row()])

        first = provider.parse(raw_batch(payload, dataset=DatasetType.REFEREE_MATCH_STATS))
        second = provider.parse(raw_batch(payload, dataset=DatasetType.REFEREE_MATCH_STATS))

        assert first[0]["referee_id"] == second[0]["referee_id"]
        assert first[0]["referee_id"].startswith(f"{EntityType.REFEREE.value}-")

    def test_provenance_identifies_the_source_row(self) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.REFEREE_MATCH_STATS)

        sources = provider.parse(batch)[0]["sources"]

        assert len(sources) == 1
        assert sources[0].provider_native_id == "E0-2025-08-16-Arsenal-Chelsea-referee"

    def test_the_candidate_round_trips_into_a_real_referee_match_stats(
        self, ingested_at: datetime
    ) -> None:
        provider = FootballDataCoUkProvider(FakeHttpClient(http_response(b"")))
        batch = raw_batch(csv_bytes([base_row()]), dataset=DatasetType.REFEREE_MATCH_STATS)
        candidate = provider.parse(batch)[0]

        stats = RefereeMatchStats(**candidate, ingested_at=ingested_at)

        assert stats.referee_name == "Michael Oliver"
        assert stats.home_yellow_cards == 1
        assert stats.away_yellow_cards == 2

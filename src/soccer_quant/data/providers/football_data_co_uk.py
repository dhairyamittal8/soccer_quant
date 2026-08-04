"""`DataProvider` adapter for football-data.co.uk's free season CSVs.

football-data.co.uk publishes one CSV per season per division, bundling
match results, multiple bookmakers' odds, and officiating data (referee
name, cards, fouls) in the same file — the shape ADR-0008's single
dataset-parameterised port exists for: one adapter, one session, one
rate-limit budget, serving `MATCH_RESULTS`, `MATCH_ODDS_HISTORICAL`, and
`REFEREE_MATCH_STATS` (M7 commit 5) by branching on which dataset was
asked for. M3's scope is the Premier League only (`docs/ROADMAP.md`), so
this adapter targets division code "E0" and does not attempt to be a
general multi-league client.

The CSV has no penalties column (verified live against the current
Premier League file) — `RefereeMatchStats` documents that gap rather than
fabricating a field this provider can never populate.

For odds it publishes *two* snapshots per bookmaker, not one: a pre-closing
set (`B365H`) and, from the 2019-2020 file onward for most books, a closing
set (`B365CH`). Both are emitted, as two observations in the same
`OddsQuote` series — see `_OddsSnapshot`, and `_pre_closing_observed_at` for
the timestamp approximation the pre-closing set requires. Availability is
detected per bookmaker *per snapshot*, because the two do not arrive
together: the 2018-2019 file, for instance, carries pre-closing columns for
every book but closing columns for Pinnacle alone.

`parse` emits candidates in canonical *shape* (`ports.py`'s `DataProvider.
parse` contract), not validated values — most fields carry the row's text
close to verbatim, and pydantic coercion at the validation boundary is what
turns "2" into `2`. The one thing that cannot be a literal passthrough is
`fixture_id`: there is no such column in the source, so it is derived here
with `derive_canonical_id`, using the exact natural-key formula
`Fixture`/`Team`/`Season` use, so this adapter's IDs agree with any other
component that derives them from the same facts.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from soccer_quant.core.exceptions import ProviderParseError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.types import MatchStatus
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

PROVIDER_ID = "football_data_co_uk"

_BASE_URL = "https://www.football-data.co.uk/mmz4281"
_DIVISION_CODE = "E0"
"""football-data.co.uk's own code for the Premier League."""

_COMPETITION_NAME = "Premier League"
_COUNTRY = "ENG"

_COMPETITION_ID: CanonicalId = derive_canonical_id(
    EntityType.COMPETITION, _COMPETITION_NAME, _COUNTRY
)
"""Computed once at import time: deterministic, so this is not a cache to invalidate."""

_SEASON_LABEL_PATTERN = re.compile(r"^(\d{4})-(\d{4})$")

_REQUIRED_COLUMNS = {"Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG"}

_DATE_FORMATS = ("%d/%m/%Y", "%d/%m/%y")
"""football-data.co.uk switched from two- to four-digit years partway through
its archive; both are tried since the season being fetched determines which
one a given file uses."""

_LONDON = ZoneInfo("Europe/London")
_DEFAULT_KICKOFF_TIME = time(12, 0)
"""Placeholder used when a row omits `Time` (common in older seasons).

Only the kickoff *date* participates in `Fixture`'s natural key, so this
placeholder cannot mint a wrong identity — it only affects the precision of
`kickoff_utc` as a descriptive field.
"""

_BOOKMAKER_COLUMNS: Mapping[str, str] = {
    "B365": "Bet365",
    "BW": "Bet&Win",
    "IW": "Interwetten",
    "PS": "Pinnacle",
    "WH": "William Hill",
    "VC": "VC Bet",
}
"""Column-prefix to bookmaker name, for the books present across most of the
Premier League archive. Deliberately curated rather than exhaustive: the full
column history includes many discontinued books, and `Max`/`Avg` columns are
excluded entirely because they describe a market-derived aggregate, not a
price ever actually on offer from one bookmaker.
"""


class _OddsSnapshot(StrEnum):
    """Which of football-data.co.uk's two published odds collections a
    column belongs to.

    The source's own `notes.txt` documents both: "The following key to
    betting odds data is described below. These are for pre-closing odds.
    For the closing odds, as below but with an additional 'C' character
    following the bookmaker abbreviation ... (e.g. B365CH = closing Bet365
    home win odds)."

    These are two genuinely distinct observations of the same market, not
    one price relabelled — which is why they are ingested as two points in
    one `OddsQuote` series (`schemas/odds.py`'s series-from-the-first-record
    design) rather than collapsed into one.
    """

    PRE_CLOSING = "pre_closing"
    CLOSING = "closing"

    @property
    def column_infix(self) -> str:
        """What separates this snapshot's columns from the other's: the
        closing set carries a "C" between the bookmaker prefix and the
        selection letter (`B365CH`), the pre-closing set nothing (`B365H`)."""
        return "C" if self is _OddsSnapshot.CLOSING else ""


_COLLECTION_WEEKDAYS = (1, 4)
"""Tuesday and Friday (`date.weekday()` numbering, Monday = 0) — the two
days football-data.co.uk documents collecting pre-closing odds on: "Betting
odds for weekend games are collected Friday afternoons, and on Tuesday
afternoons for midweek games" (`notes.txt`)."""

_COLLECTION_LOCAL_TIME = time(14, 0)
"""Midpoint of "afternoon", London local time.

The source publishes a collection *schedule*, never a per-row timestamp, so
a pre-closing quote's `observed_at` is necessarily an approximation. This is
the whole of that approximation, stated in one place: the documented
collection day is real, the hour within that afternoon is a chosen midpoint.
Consumers that need a genuine observation instant must use a provider that
publishes one; nothing downstream should read a pre-closing `observed_at`
as accurate to better than a few hours.
"""


@dataclass(frozen=True, slots=True)
class _FixtureIdentity:
    """What one CSV row needs to carry into every candidate derived from it."""

    fixture_id: CanonicalId
    kickoff_utc: datetime
    home_team: str
    away_team: str


class FootballDataCoUkProvider:
    """Serves Premier League `MATCH_RESULTS` and `MATCH_ODDS_HISTORICAL`."""

    provider_id = PROVIDER_ID
    tier = ProviderTier.FREE
    compliance_flag = ComplianceFlag.REVIEW_REQUIRED
    """No commercial-use license is published for football-data.co.uk; free
    to build against, but sign-off is required before any paid/live use."""

    supported_datasets = frozenset(
        {
            DatasetType.MATCH_RESULTS,
            DatasetType.MATCH_ODDS_HISTORICAL,
            DatasetType.REFEREE_MATCH_STATS,
        }
    )

    def __init__(self, client: HttpClient) -> None:
        self._client = client

    def rate_limit_policy(self, _dataset: DatasetType) -> RateLimitPolicy:
        return RateLimitPolicy(max_requests=1, per_seconds=2.0)

    def cache_policy(self, _dataset: DatasetType) -> CachePolicy:
        # A 1-hour TTL rather than indefinite: the same policy covers both a
        # completed season's file (genuinely immutable) and the current
        # season's (republished as the season progresses), and `CachePolicy`
        # has no per-season granularity to tell them apart.
        return CachePolicy(cacheable=True, ttl_seconds=3600.0)

    def update_pattern(self, _dataset: DatasetType) -> UpdatePattern:
        return UpdatePattern.FULL_SNAPSHOT

    def fetch_raw(self, dataset: DatasetType, params: FetchParams) -> RawBatch:
        if dataset not in self.supported_datasets:
            raise ValueError(f"{self.provider_id} does not serve {dataset}")
        if params.since is not None or params.date_range is not None or params.entity_ids:
            raise ValueError(
                f"{self.provider_id} cannot filter by since/date_range/entity_ids; it "
                "always returns the full season file, per FULL_SNAPSHOT semantics"
            )
        if not params.season_label:
            raise ValueError(
                f"{self.provider_id} requires FetchParams.season_label, e.g. '2025-2026'"
            )

        season_code = _season_code(params.season_label)
        url = f"{_BASE_URL}/{season_code}/{_DIVISION_CODE}.csv"
        batch = fetch_raw_batch(
            self._client, provider_id=self.provider_id, dataset=dataset, url=url
        )
        # `season_label` has no column of its own in the source file — it only
        # exists in the URL that was fetched — so it is threaded through
        # `request_meta` for `parse` to recover, rather than re-derived there.
        request_meta = {**dict(batch.request_meta), "season_label": params.season_label}
        return batch.model_copy(update={"request_meta": request_meta})

    def parse(self, raw: RawBatch) -> Sequence[CandidateRecord]:
        if raw.dataset not in self.supported_datasets:
            raise ProviderParseError(
                f"{self.provider_id} does not know how to parse {raw.dataset}",
                provider_id=self.provider_id,
            )
        season_label = raw.request_meta.get("season_label")
        if not season_label:
            raise ProviderParseError(
                "raw batch has no season_label in request_meta; it was not produced by "
                f"{self.provider_id}'s own fetch_raw",
                provider_id=self.provider_id,
            )

        try:
            text = raw.payload.decode("utf-8")
        except UnicodeDecodeError:
            # Older archive years are cp1252 (accented referee/team names);
            # football-data.co.uk has never published UTF-8-BOM or similar.
            text = raw.payload.decode("cp1252")

        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ProviderParseError("empty payload: no header row", provider_id=self.provider_id)
        header = set(reader.fieldnames)
        missing = _REQUIRED_COLUMNS - header
        if missing:
            raise ProviderParseError(
                f"missing required columns: {sorted(missing)}", provider_id=self.provider_id
            )
        active_bookmakers = {
            snapshot: {
                prefix: name
                for prefix, name in _BOOKMAKER_COLUMNS.items()
                if _selection_columns(prefix, snapshot).keys() <= header
            }
            for snapshot in _OddsSnapshot
        }

        season_id = _season_id(season_label)

        candidates: list[CandidateRecord] = []
        for row in reader:
            fixture = _row_fixture_identity(row, season_id)
            if fixture is None:
                # Cannot even identify the match (bad date, missing teams, or
                # a stray non-Premier-League row) — nothing to quarantine
                # against, since there is no natural key to derive an ID
                # from. Distinct from a bad *value* on an identified row,
                # which is emitted below and left for the validation layer.
                continue
            if raw.dataset is DatasetType.MATCH_RESULTS:
                candidate = _match_result_candidate(row, raw, fixture)
                if candidate is not None:
                    candidates.append(candidate)
            elif raw.dataset is DatasetType.MATCH_ODDS_HISTORICAL:
                candidates.extend(_odds_candidates(row, raw, fixture, active_bookmakers))
            else:
                candidate = _referee_match_stats_candidate(row, raw, fixture)
                if candidate is not None:
                    candidates.append(candidate)
        return candidates


def _season_code(season_label: str) -> str:
    match = _SEASON_LABEL_PATTERN.fullmatch(season_label)
    if match is None:
        raise ValueError(
            "football-data.co.uk requires a split-year season label like "
            f"'2025-2026', got {season_label!r}"
        )
    start, end = match.groups()
    if int(end) != int(start) + 1:
        raise ValueError(f"season label years must be consecutive: got {season_label!r}")
    return start[2:] + end[2:]


def _season_id(season_label: str) -> CanonicalId:
    return derive_canonical_id(EntityType.SEASON, _COMPETITION_ID, season_label)


def _team_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.TEAM, name, _COUNTRY)


def _referee_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.REFEREE, name)


def _fixture_id(
    season_id: CanonicalId, home_team_id: CanonicalId, away_team_id: CanonicalId, kickoff_date: date
) -> CanonicalId:
    return derive_canonical_id(
        EntityType.FIXTURE, _COMPETITION_ID, season_id, home_team_id, away_team_id, kickoff_date
    )


def _cell(row: Mapping[str, str | None], key: str) -> str:
    return (row.get(key) or "").strip()


def _parse_date(value: str) -> date | None:
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _parse_kickoff(row: Mapping[str, str | None]) -> datetime | None:
    match_date = _parse_date(_cell(row, "Date"))
    if match_date is None:
        return None
    kickoff_time = _DEFAULT_KICKOFF_TIME
    raw_time = _cell(row, "Time")
    if raw_time:
        try:
            kickoff_time = datetime.strptime(raw_time, "%H:%M").time()
        except ValueError:
            kickoff_time = _DEFAULT_KICKOFF_TIME
    local = datetime.combine(match_date, kickoff_time, tzinfo=_LONDON)
    return local.astimezone(UTC)


def _row_fixture_identity(
    row: Mapping[str, str | None], season_id: CanonicalId
) -> _FixtureIdentity | None:
    division = _cell(row, "Div")
    if division and division != _DIVISION_CODE:
        return None  # defensive: not a Premier League row

    home = _cell(row, "HomeTeam")
    away = _cell(row, "AwayTeam")
    if not home or not away or home == away:
        return None

    kickoff_utc = _parse_kickoff(row)
    if kickoff_utc is None:
        return None

    home_id = _team_id(home)
    away_id = _team_id(away)
    fixture_id = _fixture_id(season_id, home_id, away_id, kickoff_utc.date())
    return _FixtureIdentity(
        fixture_id=fixture_id, kickoff_utc=kickoff_utc, home_team=home, away_team=away
    )


def _source_ref(
    raw: RawBatch, fixture: _FixtureIdentity, *, suffix: str | None = None
) -> SourceRef:
    native_id = (
        f"{_DIVISION_CODE}-{fixture.kickoff_utc.date().isoformat()}-"
        f"{fixture.home_team}-{fixture.away_team}"
    )
    if suffix:
        native_id = f"{native_id}-{suffix}"
    return SourceRef(
        provider_id=raw.provider_id,
        provider_native_id=native_id,
        provider_native_name=f"{fixture.home_team} vs {fixture.away_team}",
        retrieved_at=raw.fetched_at,
    )


def _result_matches_scoreline(ftr: str, home: str, away: str) -> bool:
    try:
        home_goals, away_goals = int(home), int(away)
    except ValueError:
        return True  # not this function's job to judge the scoreline's shape
    expected = "H" if home_goals > away_goals else "A" if away_goals > home_goals else "D"
    return ftr.strip().upper() == expected


def _match_result_candidate(
    row: Mapping[str, str | None], raw: RawBatch, fixture: _FixtureIdentity
) -> CandidateRecord | None:
    full_time_home = _cell(row, "FTHG")
    full_time_away = _cell(row, "FTAG")
    if not full_time_home or not full_time_away:
        return None  # no result recorded yet for this fixture

    ftr = _cell(row, "FTR")
    if ftr and not _result_matches_scoreline(ftr, full_time_home, full_time_away):
        # FTR contradicts the scoreline: internal inconsistency in the row
        # itself, a stronger signal than an out-of-range value, so this row
        # is skipped rather than passed on for the validation layer to judge.
        return None

    candidate: dict[str, Any] = {
        "fixture_id": fixture.fixture_id,
        "kickoff_utc": fixture.kickoff_utc,
        "full_time": {"home": full_time_home, "away": full_time_away},
        "status": MatchStatus.FINISHED,
        "sources": (_source_ref(raw, fixture),),
    }
    half_time_home = _cell(row, "HTHG")
    half_time_away = _cell(row, "HTAG")
    if half_time_home and half_time_away:
        candidate["half_time"] = {"home": half_time_home, "away": half_time_away}
    return candidate


def _selection_columns(prefix: str, snapshot: _OddsSnapshot) -> Mapping[str, MatchWinnerSelection]:
    """This bookmaker's three column names for one snapshot, keyed by the
    selection each holds."""
    infix = snapshot.column_infix
    return {
        f"{prefix}{infix}H": MatchWinnerSelection.HOME,
        f"{prefix}{infix}D": MatchWinnerSelection.DRAW,
        f"{prefix}{infix}A": MatchWinnerSelection.AWAY,
    }


def _pre_closing_observed_at(kickoff_utc: datetime) -> datetime:
    """The approximate instant a row's pre-closing odds were collected: the
    most recent documented collection point strictly before kickoff.

    football-data.co.uk collects "Friday afternoons" for weekend games and
    "Tuesday afternoons" for midweek games (`notes.txt`). Rather than
    classifying a fixture as weekend or midweek — a judgement the source
    never publishes per row — this takes the later of the two candidate
    collection points that precede kickoff, which reproduces that split from
    the calendar alone: a Saturday match resolves to the Friday before it, a
    Wednesday match to the Tuesday before it, and a Monday-night match to
    the preceding Friday.

    The result is always strictly before kickoff, so a pre-closing quote can
    never be mistaken for a closing one by a point-in-time consumer, and it
    is a pure function of kickoff, so re-ingesting a season file derives the
    same `observed_at` and therefore the same `OddsQuote` identity rather
    than minting a duplicate.

    It remains an approximation of a few hours' precision — see
    `_COLLECTION_LOCAL_TIME`.
    """
    local_kickoff = kickoff_utc.astimezone(_LONDON)
    collection_points = []
    for weekday in _COLLECTION_WEEKDAYS:
        days_back = (local_kickoff.weekday() - weekday) % 7
        collected = datetime.combine(
            local_kickoff.date() - timedelta(days=days_back),
            _COLLECTION_LOCAL_TIME,
            tzinfo=_LONDON,
        )
        if collected >= local_kickoff:
            # The collection point on kickoff's own weekday has not happened
            # yet (an early-afternoon kickoff); the one a week earlier is the
            # most recent that has.
            collected -= timedelta(days=7)
        collection_points.append(collected)
    return max(collection_points).astimezone(UTC)


def _observed_at(snapshot: _OddsSnapshot, fixture: _FixtureIdentity) -> datetime:
    """When one snapshot of a row's odds was observed.

    Closing odds are collected "just before kickoff", which the source does
    not timestamp any more precisely either; kickoff is used directly, both
    because it is the closest instant the file actually carries and because
    it makes the closing quote the last observation in the series by
    construction — which is exactly the definition `schemas/odds.py` relies
    on in refusing to store a closing-line flag.
    """
    if snapshot is _OddsSnapshot.CLOSING:
        return fixture.kickoff_utc
    return _pre_closing_observed_at(fixture.kickoff_utc)


def _odds_candidates(
    row: Mapping[str, str | None],
    raw: RawBatch,
    fixture: _FixtureIdentity,
    active_bookmakers: Mapping[_OddsSnapshot, Mapping[str, str]],
) -> list[CandidateRecord]:
    candidates: list[CandidateRecord] = []
    for snapshot, bookmakers in active_bookmakers.items():
        observed_at = _observed_at(snapshot, fixture)
        for prefix, bookmaker in bookmakers.items():
            for column, selection in _selection_columns(prefix, snapshot).items():
                price = _cell(row, column)
                if not price:
                    continue
                candidates.append(
                    {
                        "fixture_id": fixture.fixture_id,
                        "bookmaker": bookmaker,
                        "runner": MatchWinnerRunner(selection=selection),
                        "price": price,
                        "observed_at": observed_at,
                        # The column prefix alone would collide between the
                        # two snapshots of one bookmaker; the infix is what
                        # keeps each candidate traceable to the column it
                        # actually came from.
                        "sources": (
                            _source_ref(raw, fixture, suffix=f"{prefix}{snapshot.column_infix}"),
                        ),
                    }
                )
    return candidates


_REFEREE_CARD_FOUL_COLUMNS = {
    "home_yellow_cards": "HY",
    "away_yellow_cards": "AY",
    "home_red_cards": "HR",
    "away_red_cards": "AR",
    "home_fouls": "HF",
    "away_fouls": "AF",
}


def _referee_match_stats_candidate(
    row: Mapping[str, str | None], raw: RawBatch, fixture: _FixtureIdentity
) -> CandidateRecord | None:
    referee_name = _cell(row, "Referee")
    if not referee_name:
        return None  # not every archived season names a referee

    candidate: dict[str, Any] = {
        "fixture_id": fixture.fixture_id,
        "referee_id": _referee_id(referee_name),
        "referee_name": referee_name,
        "kickoff_utc": fixture.kickoff_utc,
        "sources": (_source_ref(raw, fixture, suffix="referee"),),
    }
    for field, column in _REFEREE_CARD_FOUL_COLUMNS.items():
        value = _cell(row, column)
        if value:
            candidate[field] = value
    return candidate

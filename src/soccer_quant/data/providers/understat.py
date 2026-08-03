"""`DataProvider` adapter for Understat's per-team match xG history.

understat.com's team page (`/team/{Name}/{season}`) loads its match list via
one XHR to `/getTeamData/{Name}/{season}`, returning JSON directly — no HTML
to scrape, unlike the embedded-script-JSON shape older public write-ups of
this site describe; the endpoint was fetched live while building this
adapter and returns a plain `{"dates": [...], "statistics": {...}, "players":
[...]}` body. Only `dates` is this commit's concern: one entry per match the
queried team played, each carrying both sides' `xG` and which side ("h" or
"a") the queried team was on — enough to derive that team's expected goals
*and* the goals expected of its opponent (`MatchTeamStats.expected_goals`/
`expected_goals_against`) from a single fetch, with no second request needed
for the "against" half.

The endpoint 404s without an `X-Requested-With: XMLHttpRequest` header
(verified against the live endpoint) — the one reason `data/providers/http.py`
gained a `headers` parameter this commit, since neither `football_data_co_uk`
nor `clubelo` needed one.

One team-season per `fetch_raw` call, selected via `FetchParams.entity_ids`
(exactly one team) and `FetchParams.season_label`, mirroring `clubelo.py`'s
own per-team fetch shape and `football_data_co_uk.py`'s season-label
convention respectively — re-fetching returns the whole season's matches
again (`UpdatePattern.FULL_SNAPSHOT`), the same semantics both of those
adapters already use for a full-history/full-season response.

M3's Premier League-only scope carries over: `_TEAM_NAMES` maps
`football_data_co_uk.py`'s own team names to Understat's names for the
current 20 Premier League clubs, so this adapter derives identical `Team`
canonical IDs for the same club — mirroring `clubelo.py`'s `_CLUB_SLUGS`
precedent for exactly the same reason.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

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

PROVIDER_ID = "understat"

_BASE_URL = "https://understat.com"
_COMPETITION_NAME = "Premier League"
_COUNTRY = "ENG"
_COMPETITION_ID: CanonicalId = derive_canonical_id(
    EntityType.COMPETITION, _COMPETITION_NAME, _COUNTRY
)
"""Computed once at import time, and identical to
`football_data_co_uk._COMPETITION_ID` — same entity type, same natural key —
so a fixture derived here and one derived there agree without a crosswalk.
"""

_REQUEST_HEADERS: Mapping[str, str] = {"X-Requested-With": "XMLHttpRequest"}
"""Required by understat.com's own frontend AJAX call this endpoint serves;
a request without it returns 404 rather than the JSON payload."""

_TEAM_NAMES: Mapping[str, str] = {
    # football-data.co.uk name (matching clubelo.py's own naming) -> Understat's name.
    "Arsenal": "Arsenal",
    "Aston Villa": "Aston Villa",
    "Bournemouth": "Bournemouth",
    "Brentford": "Brentford",
    "Brighton": "Brighton",
    "Chelsea": "Chelsea",
    "Crystal Palace": "Crystal Palace",
    "Everton": "Everton",
    "Fulham": "Fulham",
    "Ipswich": "Ipswich",
    "Leicester": "Leicester",
    "Liverpool": "Liverpool",
    "Man City": "Manchester City",
    "Man United": "Manchester United",
    "Newcastle": "Newcastle United",
    "Nott'm Forest": "Nottingham Forest",
    "Southampton": "Southampton",
    "Tottenham": "Tottenham",
    "West Ham": "West Ham",
    "Wolves": "Wolverhampton Wanderers",
}
"""Curated, not exhaustive — the current Premier League, per M3's scope.
Mirrors `clubelo._CLUB_SLUGS`'s own precedent for a bounded, extend-as-needed
table rather than a general name-resolution service (`ARCHITECTURE.md`
§5.2's note that only one concrete adapter per domain is built ahead of
need)."""

_TEAM_ID_BY_UNDERSTAT_NAME: Mapping[str, CanonicalId] = {
    understat_name: derive_canonical_id(EntityType.TEAM, name, _COUNTRY)
    for name, understat_name in _TEAM_NAMES.items()
}
_UNDERSTAT_NAME_BY_TEAM_ID: Mapping[CanonicalId, str] = {
    team_id: understat_name for understat_name, team_id in _TEAM_ID_BY_UNDERSTAT_NAME.items()
}


class UnderstatProvider:
    """Serves `TEAM_MATCH_STATS` (xG/xGA) from Understat's per-team endpoint."""

    provider_id = PROVIDER_ID
    tier = ProviderTier.FREE
    compliance_flag = ComplianceFlag.REVIEW_REQUIRED
    """No published commercial-use license; free to build against, sign-off
    required before paid/live use — matches `football_data_co_uk`'s and
    `clubelo`'s own flag."""

    supported_datasets = frozenset({DatasetType.TEAM_MATCH_STATS})

    def __init__(self, client: HttpClient) -> None:
        self._client = client

    def rate_limit_policy(self, _dataset: DatasetType) -> RateLimitPolicy:
        return RateLimitPolicy(max_requests=1, per_seconds=2.0)

    def cache_policy(self, _dataset: DatasetType) -> CachePolicy:
        # A 1-hour TTL rather than indefinite, matching football_data_co_uk's
        # own reasoning: the current season's data is republished as more
        # matches are played (and existing xG values are occasionally
        # revised), while a completed season is effectively immutable —
        # `CachePolicy` has no per-season granularity to tell them apart.
        return CachePolicy(cacheable=True, ttl_seconds=3600.0)

    def update_pattern(self, _dataset: DatasetType) -> UpdatePattern:
        return UpdatePattern.FULL_SNAPSHOT

    def fetch_raw(self, dataset: DatasetType, params: FetchParams) -> RawBatch:
        if dataset not in self.supported_datasets:
            raise ValueError(f"{self.provider_id} does not serve {dataset}")
        if params.since is not None or params.date_range is not None:
            raise ValueError(
                f"{self.provider_id} cannot filter by since/date_range; it always "
                "returns a team's full season match list, per FULL_SNAPSHOT semantics"
            )
        if not params.season_label:
            raise ValueError(
                f"{self.provider_id} requires FetchParams.season_label, e.g. '2025-2026'"
            )
        if len(params.entity_ids) != 1:
            raise ValueError(
                f"{self.provider_id} requires exactly one team in "
                "FetchParams.entity_ids per fetch_raw call, got "
                f"{len(params.entity_ids)}"
            )

        team_id = params.entity_ids[0]
        understat_name = _UNDERSTAT_NAME_BY_TEAM_ID.get(team_id)
        if understat_name is None:
            raise ValueError(f"{self.provider_id} has no known team name for team {team_id!r}")

        season = _understat_season(params.season_label)
        url = f"{_BASE_URL}/getTeamData/{quote(understat_name)}/{season}"
        batch = fetch_raw_batch(
            self._client,
            provider_id=self.provider_id,
            dataset=dataset,
            url=url,
            headers=_REQUEST_HEADERS,
        )
        # Neither `team_id` nor `season_label` has a column of its own in the
        # response body — they only exist in which URL was fetched — so both
        # are threaded through `request_meta` for `parse` to recover, same
        # precedent as `clubelo.py`'s `team_id` and `football_data_co_uk.py`'s
        # `season_label`.
        request_meta = {
            **dict(batch.request_meta),
            "team_id": str(team_id),
            "season_label": params.season_label,
        }
        return batch.model_copy(update={"request_meta": request_meta})

    def parse(self, raw: RawBatch) -> Sequence[CandidateRecord]:
        if raw.dataset not in self.supported_datasets:
            raise ProviderParseError(
                f"{self.provider_id} does not know how to parse {raw.dataset}",
                provider_id=self.provider_id,
            )
        team_id_str = raw.request_meta.get("team_id")
        season_label = raw.request_meta.get("season_label")
        if not team_id_str or not season_label:
            raise ProviderParseError(
                "raw batch has no team_id/season_label in request_meta; it was not "
                f"produced by {self.provider_id}'s own fetch_raw",
                provider_id=self.provider_id,
            )
        team_id = CanonicalId(team_id_str)

        try:
            payload: Any = json.loads(raw.payload)
        except json.JSONDecodeError as exc:
            raise ProviderParseError(
                f"could not parse payload as JSON: {exc}", provider_id=self.provider_id
            ) from exc

        if not isinstance(payload, dict) or "dates" not in payload:
            raise ProviderParseError(
                "payload has no 'dates' key: not an understat getTeamData response",
                provider_id=self.provider_id,
            )

        season_id = _season_id(season_label)
        candidates: list[CandidateRecord] = []
        for entry in payload["dates"]:
            candidate = _match_team_stats_candidate(entry, raw, team_id, season_id)
            if candidate is not None:
                candidates.append(candidate)
        return candidates


def _season_id(season_label: str) -> CanonicalId:
    return derive_canonical_id(EntityType.SEASON, _COMPETITION_ID, season_label)


def _understat_season(season_label: str) -> str:
    """The URL segment understat.com expects: a season's start year, e.g.
    `"2025"` for `"2025-2026"` — the page title and the AJAX call both
    confirm this against the live site (`/team/.../2023` serves "the
    2023/2024 season")."""
    parts = season_label.split("-")
    if len(parts) != 2 or not all(part.isdigit() and len(part) == 4 for part in parts):
        raise ValueError(
            f"{PROVIDER_ID} requires a split-year season label like '2025-2026', "
            f"got {season_label!r}"
        )
    start, end = int(parts[0]), int(parts[1])
    if end != start + 1:
        raise ValueError(f"season label years must be consecutive: got {season_label!r}")
    return parts[0]


def _parse_kickoff(value: object) -> datetime | None:
    """Understat's `datetime` field, e.g. `"2023-08-14 19:00:00"`.

    Treated as already UTC — not converted from a local kickoff time the way
    `football_data_co_uk._parse_kickoff` converts from Europe/London, because
    Understat serves this field pre-converted (verified against a live
    fixture: Manchester United vs Wolves kicked off at 20:00 BST on
    2023-08-14, and the API reports "19:00:00" for it, i.e. UTC).
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        naive = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return naive.replace(tzinfo=UTC)


def _match_team_stats_candidate(
    entry: object, raw: RawBatch, team_id: CanonicalId, season_id: CanonicalId
) -> CandidateRecord | None:
    if not isinstance(entry, dict) or not entry.get("isResult"):
        return None  # not yet played -- nothing to report

    side = entry.get("side")
    if side not in ("h", "a"):
        return None
    is_home = side == "h"

    home_info, away_info = entry.get("h"), entry.get("a")
    if not isinstance(home_info, dict) or not isinstance(away_info, dict):
        return None
    home_name = str(home_info.get("title") or "").strip()
    away_name = str(away_info.get("title") or "").strip()
    if not home_name or not away_name:
        return None

    home_id: CanonicalId | None
    away_id: CanonicalId | None
    if is_home:
        home_id, away_id = team_id, _TEAM_ID_BY_UNDERSTAT_NAME.get(away_name)
    else:
        home_id, away_id = _TEAM_ID_BY_UNDERSTAT_NAME.get(home_name), team_id
    if home_id is None or away_id is None:
        return None  # the opponent is outside M3's Premier League scope

    kickoff_utc = _parse_kickoff(entry.get("datetime"))
    if kickoff_utc is None:
        return None

    xg = entry.get("xG")
    if not isinstance(xg, dict):
        return None
    own_xg = xg.get(side)
    opponent_xg = xg.get("a" if is_home else "h")
    if own_xg is None or opponent_xg is None:
        return None

    fixture_id = derive_canonical_id(
        EntityType.FIXTURE, _COMPETITION_ID, season_id, home_id, away_id, kickoff_utc.date()
    )

    return {
        "fixture_id": fixture_id,
        "team_id": team_id,
        "kickoff_utc": kickoff_utc,
        "is_home": is_home,
        "expected_goals": own_xg,
        "expected_goals_against": opponent_xg,
        "sources": (
            SourceRef(
                provider_id=raw.provider_id,
                provider_native_id=f"{entry.get('id')}-{team_id}",
                provider_native_name=f"{home_name} vs {away_name}",
                retrieved_at=raw.fetched_at,
            ),
        ),
    }

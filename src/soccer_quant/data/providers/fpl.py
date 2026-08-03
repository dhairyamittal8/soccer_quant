"""`DataProvider` adapter for the Fantasy Premier League API's player
availability status.

`https://fantasy.premierleague.com/api/bootstrap-static/` is the FPL
frontend's own bulk data endpoint (JSON, no key, no auth — verified live
while building this adapter) and includes, for every player, a `status`
code (`"a"` available, `"d"` doubtful, `"i"` injured, `"s"` suspended,
`"u"` unavailable — departed/out on loan/similar), free-text `news`, a
`chance_of_playing_next_round` percentage, and `news_added`, the instant
that status was last updated. That last field is what makes this usable
as a point-in-time fact rather than only a live snapshot: it is threaded
into `PlayerAvailability.as_of` directly, so a status recorded today is
correctly dated to when it actually changed, not to whenever this system
happened to poll.

One fetch returns every Premier League club's full squad at once — there
is no per-team endpoint — so, unlike `clubelo.py`/`understat.py`,
`fetch_raw` takes no `entity_ids`; it always returns everything, matching
`UpdatePattern.FULL_SNAPSHOT`. `parse` emits a candidate only for players
whose `status` is not `"a"`: an available player with no news is not a
dated fact worth a row (`PlayerAvailability.as_of` is required), and
polling repeatedly would otherwise write a fresh "still available, no
news" row every run for the vast majority of a squad.

M3's Premier League-only scope carries over: `_TEAM_NAMES` maps
`football_data_co_uk.py`'s own team names to FPL's names for the current
20 clubs, mirroring `clubelo._CLUB_SLUGS`'s and `understat._TEAM_NAMES`'s
own precedent, so this adapter derives identical `Team` canonical IDs for
the same club.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime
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
from soccer_quant.data.schemas.observations import PlayerAvailabilityStatus

PROVIDER_ID = "fpl"

_BASE_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
_COUNTRY = "ENG"

_TEAM_NAMES: Mapping[str, str] = {
    # football-data.co.uk name (matching clubelo.py's/understat.py's own
    # naming) -> the FPL API's own team "name" field.
    "Arsenal": "Arsenal",
    "Aston Villa": "Aston Villa",
    "Bournemouth": "Bournemouth",
    "Brentford": "Brentford",
    "Brighton": "Brighton",
    "Chelsea": "Chelsea",
    "Crystal Palace": "Crystal Palace",
    "Everton": "Everton",
    "Fulham": "Fulham",
    "Ipswich": "Ipswich Town",
    "Leicester": "Leicester City",
    "Liverpool": "Liverpool",
    "Man City": "Man City",
    "Man United": "Man Utd",
    "Newcastle": "Newcastle",
    "Nott'm Forest": "Nott'm Forest",
    "Southampton": "Southampton",
    "Tottenham": "Spurs",
    "West Ham": "West Ham",
    "Wolves": "Wolves",
}
"""Curated, not exhaustive — the current Premier League, per M3's scope.
Mirrors `clubelo._CLUB_SLUGS`'s own precedent for a bounded, extend-as-
needed table rather than a general name-resolution service."""

_TEAM_ID_BY_FPL_NAME: Mapping[str, CanonicalId] = {
    fpl_name: derive_canonical_id(EntityType.TEAM, name, _COUNTRY)
    for name, fpl_name in _TEAM_NAMES.items()
}

_STATUS_BY_CODE: Mapping[str, PlayerAvailabilityStatus] = {
    "a": PlayerAvailabilityStatus.AVAILABLE,
    "d": PlayerAvailabilityStatus.DOUBTFUL,
    "i": PlayerAvailabilityStatus.INJURED,
    "s": PlayerAvailabilityStatus.SUSPENDED,
    "u": PlayerAvailabilityStatus.UNAVAILABLE,
}


class FplProvider:
    """Serves `PLAYER_AVAILABILITY` from the FPL bulk player-status endpoint."""

    provider_id = PROVIDER_ID
    tier = ProviderTier.FREE
    compliance_flag = ComplianceFlag.REVIEW_REQUIRED
    """No published commercial-use license; free to build against, sign-off
    required before paid/live use — matches every other free adapter's own
    flag in this codebase."""

    supported_datasets = frozenset({DatasetType.PLAYER_AVAILABILITY})

    def __init__(self, client: HttpClient) -> None:
        self._client = client

    def rate_limit_policy(self, _dataset: DatasetType) -> RateLimitPolicy:
        return RateLimitPolicy(max_requests=1, per_seconds=2.0)

    def cache_policy(self, _dataset: DatasetType) -> CachePolicy:
        # Short TTL, not the 1-hour used for season-file adapters: player
        # status changes far more often (daily press conferences, live
        # in-match cards) than a CSV a vendor republishes hourly at most.
        return CachePolicy(cacheable=True, ttl_seconds=900.0)

    def update_pattern(self, _dataset: DatasetType) -> UpdatePattern:
        return UpdatePattern.FULL_SNAPSHOT

    def fetch_raw(self, dataset: DatasetType, params: FetchParams) -> RawBatch:
        if dataset not in self.supported_datasets:
            raise ValueError(f"{self.provider_id} does not serve {dataset}")
        if params.entity_ids or params.season_label or params.date_range or params.since:
            raise ValueError(
                f"{self.provider_id} cannot filter by entity_ids/season_label/"
                "date_range/since; it always returns every club's full squad, "
                "per FULL_SNAPSHOT semantics"
            )
        return fetch_raw_batch(
            self._client, provider_id=self.provider_id, dataset=dataset, url=_BASE_URL
        )

    def parse(self, raw: RawBatch) -> Sequence[CandidateRecord]:
        if raw.dataset not in self.supported_datasets:
            raise ProviderParseError(
                f"{self.provider_id} does not know how to parse {raw.dataset}",
                provider_id=self.provider_id,
            )

        try:
            payload: Any = json.loads(raw.payload)
        except json.JSONDecodeError as exc:
            raise ProviderParseError(
                f"could not parse payload as JSON: {exc}", provider_id=self.provider_id
            ) from exc

        if not isinstance(payload, dict) or "teams" not in payload or "elements" not in payload:
            raise ProviderParseError(
                "payload has no 'teams'/'elements' keys: not an FPL " "bootstrap-static response",
                provider_id=self.provider_id,
            )

        team_id_by_fpl_team_id = _team_id_by_fpl_team_id(payload["teams"])

        candidates: list[CandidateRecord] = []
        for element in payload["elements"]:
            candidate = _availability_candidate(element, raw, team_id_by_fpl_team_id)
            if candidate is not None:
                candidates.append(candidate)
        return candidates


def _team_id_by_fpl_team_id(teams: object) -> dict[int, CanonicalId]:
    """Map FPL's own numeric team id -> our canonical team id, resolved via
    `_TEAM_NAMES`. A team outside M3's curated roster (a newly promoted
    club, say) has no entry and is silently excluded downstream — the same
    "outside scope" handling `understat.py` gives an unrecognised opponent.
    """
    if not isinstance(teams, list):
        return {}
    resolved: dict[int, CanonicalId] = {}
    for team in teams:
        if not isinstance(team, dict):
            continue
        fpl_id = team.get("id")
        name = team.get("name")
        if not isinstance(fpl_id, int) or not isinstance(name, str):
            continue
        team_id = _TEAM_ID_BY_FPL_NAME.get(name)
        if team_id is not None:
            resolved[fpl_id] = team_id
    return resolved


def _parse_as_of(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        # FPL's own ISO 8601 timestamps end in "Z"; datetime.fromisoformat
        # only accepts "+00:00" before Python 3.11's relaxed parser, which
        # this project's >=3.12 floor already guarantees, but the explicit
        # replace keeps this robust to that specific vendor quirk regardless.
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _parse_birth_date(value: object) -> date | None:
    """`birth_date` joins the player's name in the natural key `player_id`
    is derived from — a name alone is not unique (multiple pros share
    common names), and FPL's own payload happens to publish this."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _availability_candidate(
    element: object, raw: RawBatch, team_id_by_fpl_team_id: Mapping[int, CanonicalId]
) -> CandidateRecord | None:
    if not isinstance(element, dict):
        return None

    status_code = element.get("status")
    if not isinstance(status_code, str) or status_code == "a" or status_code not in _STATUS_BY_CODE:
        return None  # available (nothing dated to report) or an unrecognised code

    fpl_team_id = element.get("team")
    team_id = team_id_by_fpl_team_id.get(fpl_team_id) if isinstance(fpl_team_id, int) else None
    if team_id is None:
        return None  # outside M3's Premier League scope

    as_of = _parse_as_of(element.get("news_added"))
    if as_of is None:
        return None  # nothing to date this status to

    first_name = str(element.get("first_name") or "").strip()
    second_name = str(element.get("second_name") or "").strip()
    if not first_name or not second_name:
        return None
    birth_date = _parse_birth_date(element.get("birth_date"))
    if birth_date is None:
        return None  # no stable key to derive a player identity from
    player_id = derive_canonical_id(
        EntityType.PLAYER, f"{first_name} {second_name}", birth_date, _COUNTRY
    )

    news = element.get("news")
    reason = news.strip() if isinstance(news, str) and news.strip() else None

    chance = element.get("chance_of_playing_next_round")
    chance_of_playing_pct = float(chance) if isinstance(chance, int | float) else None

    element_id = element.get("id")

    return {
        "player_id": player_id,
        "team_id": team_id,
        "status": _STATUS_BY_CODE[status_code],
        "as_of": as_of,
        "reason": reason,
        "chance_of_playing_pct": chance_of_playing_pct,
        "sources": (
            SourceRef(
                provider_id=raw.provider_id,
                provider_native_id=f"{element_id}-{as_of.isoformat()}",
                provider_native_name=f"{first_name} {second_name}",
                retrieved_at=raw.fetched_at,
            ),
        ),
    }

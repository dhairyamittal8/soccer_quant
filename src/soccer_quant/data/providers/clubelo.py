"""`DataProvider` adapter for ClubElo's free Elo rating history API.

clubelo.com publishes each club's full Elo rating history as one CSV via
`http://api.clubelo.com/{ClubSlug}` — one row per period the club held a
given rating, with `From`/`To` marking that period's validity. Re-fetching
returns the whole history again (a later run can revise an earlier period
if ClubElo recomputes retroactively), which is exactly the
`UpdatePattern.FULL_SNAPSHOT` semantics `football_data_co_uk.py` already
established for a full-history CSV, so this adapter follows the same
shape: one club per `fetch_raw` call, selected via `FetchParams.entity_ids`
(exactly one team), per ADR-0008's single dataset-parameterised port.

M3's Premier League-only scope (`docs/ROADMAP.md`) is carried over here:
`_CLUB_SLUGS` maps the team names `football_data_co_uk.py` uses to ClubElo's
own club slugs, so both adapters derive identical `Team` canonical IDs for
the same club — a rating and a result for "Arsenal" join on one `team_id`
without a crosswalk step existing yet.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from datetime import date, datetime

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

PROVIDER_ID = "clubelo"
RATING_SYSTEM = "clubelo"

_BASE_URL = "http://api.clubelo.com"
_COUNTRY = "ENG"

_CLUB_SLUGS: Mapping[str, str] = {
    # Team name, matching `football_data_co_uk.py`'s own naming -> ClubElo slug.
    "Arsenal": "Arsenal",
    "Aston Villa": "AstonVilla",
    "Bournemouth": "Bournemouth",
    "Brentford": "Brentford",
    "Brighton": "Brighton",
    "Chelsea": "Chelsea",
    "Crystal Palace": "CrystalPalace",
    "Everton": "Everton",
    "Fulham": "Fulham",
    "Ipswich": "Ipswich",
    "Leicester": "Leicester",
    "Liverpool": "Liverpool",
    "Man City": "ManCity",
    "Man United": "ManUnited",
    "Newcastle": "Newcastle",
    "Nott'm Forest": "NottmForest",
    "Southampton": "Southampton",
    "Tottenham": "Tottenham",
    "West Ham": "WestHam",
    "Wolves": "Wolves",
}
"""Curated, not exhaustive — the current Premier League, per M3's scope.
Mirrors `football_data_co_uk._BOOKMAKER_COLUMNS`'s own precedent for a
bounded, extend-as-needed table rather than a general name-resolution
service, which is a crosswalk-layer concern (`ARCHITECTURE.md` §5.2's own
note that only one concrete adapter per domain is built ahead of need).
"""

_TEAM_ID_BY_SLUG: Mapping[str, CanonicalId] = {
    slug: derive_canonical_id(EntityType.TEAM, name, _COUNTRY) for name, slug in _CLUB_SLUGS.items()
}
_SLUG_BY_TEAM_ID: Mapping[CanonicalId, str] = {
    team_id: slug for slug, team_id in _TEAM_ID_BY_SLUG.items()
}

_REQUIRED_COLUMNS = {"Club", "Elo", "From", "To"}


class ClubEloProvider:
    """Serves `TEAM_RATING` from ClubElo's free per-club history endpoint."""

    provider_id = PROVIDER_ID
    tier = ProviderTier.FREE
    compliance_flag = ComplianceFlag.REVIEW_REQUIRED
    """No published commercial-use license; free to build against, sign-off
    required before paid/live use — matches `football_data_co_uk`'s own flag."""

    supported_datasets = frozenset({DatasetType.TEAM_RATING})

    def __init__(self, client: HttpClient) -> None:
        self._client = client

    def rate_limit_policy(self, _dataset: DatasetType) -> RateLimitPolicy:
        return RateLimitPolicy(max_requests=1, per_seconds=2.0)

    def cache_policy(self, _dataset: DatasetType) -> CachePolicy:
        return CachePolicy(cacheable=True, ttl_seconds=3600.0)

    def update_pattern(self, _dataset: DatasetType) -> UpdatePattern:
        return UpdatePattern.FULL_SNAPSHOT

    def fetch_raw(self, dataset: DatasetType, params: FetchParams) -> RawBatch:
        if dataset not in self.supported_datasets:
            raise ValueError(f"{self.provider_id} does not serve {dataset}")
        if params.since is not None or params.date_range is not None:
            raise ValueError(
                f"{self.provider_id} cannot filter by since/date_range; it always "
                "returns a club's full rating history, per FULL_SNAPSHOT semantics"
            )
        if len(params.entity_ids) != 1:
            raise ValueError(
                f"{self.provider_id} requires exactly one team in "
                "FetchParams.entity_ids per fetch_raw call, got "
                f"{len(params.entity_ids)}"
            )

        team_id = params.entity_ids[0]
        slug = _SLUG_BY_TEAM_ID.get(team_id)
        if slug is None:
            raise ValueError(f"{self.provider_id} has no known ClubElo slug for team {team_id!r}")

        url = f"{_BASE_URL}/{slug}"
        batch = fetch_raw_batch(
            self._client, provider_id=self.provider_id, dataset=dataset, url=url
        )
        # `team_id` has no column of its own in the source file — it only
        # exists in which URL was fetched — so it is threaded through
        # `request_meta` for `parse` to recover, rather than re-derived
        # there from the club name alone (which `parse` should not need to
        # re-resolve against `_CLUB_SLUGS` a second time).
        request_meta = {**dict(batch.request_meta), "team_id": str(team_id)}
        return batch.model_copy(update={"request_meta": request_meta})

    def parse(self, raw: RawBatch) -> Sequence[CandidateRecord]:
        if raw.dataset not in self.supported_datasets:
            raise ProviderParseError(
                f"{self.provider_id} does not know how to parse {raw.dataset}",
                provider_id=self.provider_id,
            )
        team_id_str = raw.request_meta.get("team_id")
        if not team_id_str:
            raise ProviderParseError(
                "raw batch has no team_id in request_meta; it was not produced by "
                f"{self.provider_id}'s own fetch_raw",
                provider_id=self.provider_id,
            )
        team_id = CanonicalId(team_id_str)

        try:
            text = raw.payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProviderParseError(
                f"could not decode payload as UTF-8: {exc}", provider_id=self.provider_id
            ) from exc

        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ProviderParseError("empty payload: no header row", provider_id=self.provider_id)
        missing = _REQUIRED_COLUMNS - set(reader.fieldnames)
        if missing:
            raise ProviderParseError(
                f"missing required columns: {sorted(missing)}", provider_id=self.provider_id
            )

        candidates: list[CandidateRecord] = []
        for row in reader:
            candidate = _rating_candidate(row, raw, team_id)
            if candidate is not None:
                candidates.append(candidate)
        return candidates


def _cell(row: Mapping[str, str | None], key: str) -> str:
    return (row.get(key) or "").strip()


def _parse_date(value: str) -> date | None:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def _rating_candidate(
    row: Mapping[str, str | None], raw: RawBatch, team_id: CanonicalId
) -> CandidateRecord | None:
    club = _cell(row, "Club")
    elo = _cell(row, "Elo")
    from_str = _cell(row, "From")
    if not club or not elo or not from_str:
        return None  # an incomplete row -- nothing to quarantine against, no candidate to emit

    as_of = _parse_date(from_str)
    if as_of is None:
        return None

    return {
        "team_id": team_id,
        "rating_system": RATING_SYSTEM,
        "as_of": as_of,
        "rating": elo,
        "sources": (
            SourceRef(
                provider_id=raw.provider_id,
                provider_native_id=f"{club}-{from_str}",
                provider_native_name=club,
                retrieved_at=raw.fetched_at,
            ),
        ),
    }

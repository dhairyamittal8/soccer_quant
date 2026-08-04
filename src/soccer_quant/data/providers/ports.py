"""The provider port: what a data source must look like from the inside.

One `Protocol`, parameterised by which dataset is being fetched — not one
interface per data domain. ADR-0008 records why: the per-domain design had no
caller (no domain-layer code ever touches a provider; models and pricing read
Gold), real providers serve several domains each, and rate-limit, cache, and
update-pattern policy vary per dataset *within* one provider, so `(provider,
dataset)` is the natural unit.

An adapter implements exactly two methods with behaviour, `fetch_raw` and
`parse`, plus three that declare policy. Everything cross-cutting — retry,
rate limiting, caching, ingestion logging — is applied *around* the adapter by
composition rather than inherited into it, so a provider's quirks cannot leak
into shared infrastructure and a shared bug cannot leak into every provider.
That wrapper is behaviour and therefore arrives with the first real adapter in
M3; this module defines only the contract it will wrap.

The separation between `fetch_raw` and `parse` is what makes Bronze replay
possible. `fetch_raw` returns the provider's bytes untouched, which are stored
immutably; `parse` is a pure function from those bytes to canonical records.
When a parser bug is found six months later, Silver and Gold are rebuilt from
stored Bronze without re-fetching anything — which matters most for scraped
sources, where the original page no longer exists to re-fetch.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any, Protocol, Self, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.types import DateRange, UtcDatetime

type CandidateRecord = Mapping[str, Any]
"""A record in canonical *shape*, whose values are not yet validated.

What `parse` emits and what the validation layer consumes. `Any` is honest
here rather than lazy: these are values that came off a CSV row or an HTML
table and have not yet been proven to be anything. Narrowing the type would
assert a guarantee that does not exist until validation provides it — which is
precisely the boundary this type marks.
"""


class DatasetType(StrEnum):
    """A kind of data a provider can serve.

    These correspond to the data domains in docs/ARCHITECTURE.md §5.1. They
    are enum members rather than separate interfaces (ADR-0008), which is what
    lets one provider declare several and lets policy vary per dataset within
    a provider.
    """

    FIXTURES = "fixtures"
    MATCH_RESULTS = "match_results"
    MATCH_ODDS_HISTORICAL = "match_odds_historical"
    MATCH_ODDS_LIVE = "match_odds_live"
    TEAM_MATCH_STATS = "team_match_stats"
    PLAYER_MATCH_STATS = "player_match_stats"
    TEAM_RATING = "team_rating"
    MARKET_VALUE = "market_value"
    TRANSFER = "transfer"
    WEATHER = "weather"
    PLAYER_AVAILABILITY = "player_availability"
    REFEREE_MATCH_STATS = "referee_match_stats"


class UpdatePattern(StrEnum):
    """How a dataset changes between fetches.

    Declared per (provider, dataset) so the ingestion pipeline can handle
    incremental updates generically instead of each adapter reimplementing
    "what is new since last time" — the place where subtle duplication and
    silent gaps both originate.
    """

    FULL_SNAPSHOT = "full_snapshot"
    """The provider republishes the whole set each time; diff to find changes.

    Typical of season-long CSV exports. Note that a full snapshot can *revise*
    past rows, not just add new ones, which is why diffing beats appending.
    """

    APPEND_ONLY = "append_only"
    """New records accumulate; a watermark on the last seen record suffices."""

    SLOWLY_CHANGING = "slowly_changing"
    """A state that changes over time — a rating, a valuation.

    Always appended as a new `as_of`-dated row rather than overwriting, because
    the history *is* the data: a rating with only its current value cannot
    support a point-in-time backtest.
    """

    EVENT_STREAM = "event_stream"
    """Every observation is inherently new — odds movement.

    There is no "latest" to diff against, because each timestamped quote is a
    distinct fact rather than a revision of a previous one.
    """


class ProviderTier(StrEnum):
    """Whether a provider is free or contracted.

    Nothing in the system branches on this except merge precedence
    (`DATA_LAYER_DESIGN.md` §7) — the point of the adapter pattern is that a
    paid provider is otherwise indistinguishable from a free one.
    """

    FREE = "free"
    PAID = "paid"


class ComplianceFlag(StrEnum):
    """The legal standing of using this provider's data.

    Carried in the system rather than left in a code comment someone has to
    remember to check (`DATA_LAYER_DESIGN.md` §14). Some sources this platform
    would otherwise use are ToS-ambiguous for commercial use, and that risk
    should be queryable — "which of our Gold fields depend on a RESTRICTED
    source" is a question that must be answerable before, not after, the data
    reaches a decision that moves capital.
    """

    CLEAR = "clear"
    REVIEW_REQUIRED = "review_required"
    RESTRICTED = "restricted"
    """Not usable without explicit sign-off. An adapter flagged RESTRICTED
    should be disableable by configuration without breaking the rest of the
    pipeline, so that turning it off is a config change rather than a
    deployment."""


class RateLimitPolicy(BaseModel):
    """How fast this provider may be called for a given dataset."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_requests: int = Field(gt=0)
    per_seconds: float = Field(gt=0.0)
    max_concurrent: int = Field(default=1, gt=0)
    """Concurrent in-flight requests. Defaults to 1 — serial.

    A deliberately conservative default. Free sources are the ones most likely
    to respond to parallel requests with a ban rather than a 429, and a banned
    scraper costs far more time than a slow one.
    """

    @property
    def min_interval_seconds(self) -> float:
        """Average spacing between requests implied by this policy."""
        return self.per_seconds / self.max_requests


class CachePolicy(BaseModel):
    """Whether and how long a fetched payload may be reused."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cacheable: bool = True
    ttl_seconds: float | None = Field(default=None, gt=0.0)
    """`None` means cache indefinitely.

    Correct for genuinely immutable data — a completed season's results do not
    change — and wrong for anything still moving. Live odds must set
    `cacheable=False` rather than a short TTL: a cached quote served as current
    is a stale price, and acting on one is worse than having no price at all.
    """


class FetchParams(BaseModel):
    """What to fetch. Adapters interpret the subset their provider supports.

    A typed model rather than a free-form dict, so that a caller's typo is a
    type error instead of a silently ignored parameter that returns the whole
    dataset. Every field is optional because providers differ in what they
    accept — an adapter given a parameter it cannot honour should fail loudly
    rather than quietly returning more than was asked for.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    competition_id: CanonicalId | None = None
    season_label: str | None = None
    date_range: DateRange | None = None

    since: UtcDatetime | None = None
    """Watermark for `APPEND_ONLY` datasets: fetch only what is newer."""

    entity_ids: tuple[CanonicalId, ...] = ()
    """Specific entities to fetch for, e.g. the fixtures needing weather.

    Empty means "everything matching the other parameters", which is the
    common case for bulk historical fetches.
    """


class RawBatch(BaseModel):
    """Exactly what a provider returned, plus enough context to replay it.

    This is the Bronze record. It is never edited, and its payload is stored
    byte-for-byte before any parsing happens — that is what makes the system
    auditable and lets Silver and Gold be rebuilt after a parser fix without
    re-fetching from a source that may no longer serve the same bytes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_id: str = Field(min_length=1)
    dataset: DatasetType
    fetched_at: UtcDatetime
    payload: bytes
    content_hash: str = ""
    """SHA-256 of the payload, derived on construction.

    Derived rather than supplied for the same reason canonical IDs are: a hash
    that can disagree with the bytes it describes is worse than no hash, since
    the entire point is detecting exactly that disagreement. A supplied value
    is verified and rejected on mismatch, so a Bronze record whose payload was
    altered in storage or transit cannot be silently re-admitted.

    It also gives the ingestion pipeline a cheap "has this changed since last
    time" test for `FULL_SNAPSHOT` sources, without parsing.
    """

    request_meta: Mapping[str, str] = Field(default_factory=dict)
    """URL, query parameters, response headers — whatever makes the fetch
    reproducible and the response explicable months later. Deliberately
    stringly-typed: this is a diagnostic record, not something code branches
    on."""

    @model_validator(mode="after")
    def _verify_content_hash(self) -> Self:
        expected = hashlib.sha256(self.payload).hexdigest()
        if not self.content_hash:
            # See envelope.CanonicalRecord for why `object.__setattr__` is
            # used to populate a derived field on a frozen model.
            object.__setattr__(self, "content_hash", expected)
            return self
        if self.content_hash != expected:
            raise ValueError(
                "content_hash does not match payload: the payload has been "
                "altered, or the hash was computed over different bytes"
            )
        return self


@runtime_checkable
class DataProvider(Protocol):
    """The contract every vendor adapter implements.

    Properties rather than plain attributes so that an implementation may
    satisfy them with either a class attribute or a computed property; a
    mutable-attribute declaration would forbid the latter for no benefit.

    No adapter is implemented in Milestone 2. Expect this Protocol to be
    revised the first time a real payload is mapped against it — the interface
    is a hypothesis until an adapter validates it, and revising it then is the
    process working, not a defect (docs/ARCHITECTURE.md §8.2).
    """

    @property
    def provider_id(self) -> str:
        """Stable identifier, used in provenance and precedence configuration.

        Must not change once data has been ingested under it: it appears in
        every `SourceRef` and in the merge-precedence config, so renaming it
        orphans both.
        """

    @property
    def tier(self) -> ProviderTier: ...

    @property
    def compliance_flag(self) -> ComplianceFlag: ...

    @property
    def supported_datasets(self) -> frozenset[DatasetType]:
        """Which datasets this provider can serve.

        A runtime declaration rather than a static type, which is the trade
        ADR-0008 accepts: "who can serve xG" becomes a query over the provider
        registry instead of a compile-time question. In exchange, one provider
        is one object, with one session, one credential, and one rate-limit
        budget.
        """

    def rate_limit_policy(self, dataset: DatasetType) -> RateLimitPolicy: ...

    def cache_policy(self, dataset: DatasetType) -> CachePolicy: ...

    def update_pattern(self, dataset: DatasetType) -> UpdatePattern: ...

    def fetch_raw(self, dataset: DatasetType, params: FetchParams) -> RawBatch:
        """Retrieve the provider's response, untransformed.

        Implementations must not parse, filter, or normalise here. Anything
        this method discards is discarded permanently, since Bronze is the
        only copy and the source may not serve the same bytes again.

        Raises:
            ProviderFetchError: The provider could not be reached, or
                returned a transport-level error. Retryable.
            RateLimitError: The provider's rate limit was hit, or would be by
                proceeding.
            ProviderUnavailableError: This provider is disabled by
                configuration or its `compliance_flag`, for this dataset.

        This is `ProviderError`'s contract, stated here rather than left
        implicit: the pipeline's failure-isolation policy — one provider
        failing degrades that provider's contribution, never the run — is
        written as a single `except ProviderError`, and that only works if
        every implementation actually raises from this family rather than
        letting a provider-specific exception (an HTTP client's own timeout
        type, a scraping library's parse error) escape uncaught. Wrapping at
        the adapter boundary is `fetch_raw`'s responsibility, not the
        retry/rate-limit/cache wrapper's — see the module docstring.
        `ProviderParseError` is `parse`'s exception, not this method's:
        `fetch_raw` must not parse.
        """

    def parse(self, raw: RawBatch) -> Sequence[CandidateRecord]:
        """Map a raw payload into canonical *shape* — field names, not values.

        Returns candidates, not validated records. An adapter that constructed
        canonical models directly would raise on the first malformed row and
        have no way to report it: the row would either abort the batch or be
        swallowed by a `try` inside the adapter, and both outcomes lose the
        information that a provider is drifting. Emitting candidates lets the
        validation layer accept what is valid and quarantine the rest *with a
        reason*, which is the whole point of §5.3.1.

        This is a deliberate departure from the sketch in
        `DATA_LAYER_DESIGN.md` §3, which had `parse` returning canonical
        records. Translation and validation are separate concerns, and only
        one of them is provider-specific.

        Must be pure: same bytes in, same candidates out, with no network
        access and no dependence on the current time. Purity is what makes
        Bronze replay meaningful — a parser that consulted anything external
        could produce different Silver from identical Bronze, and the audit
        trail would prove nothing.

        Raises:
            ProviderParseError: The payload cannot be interpreted *at all* —
                not a CSV/HTML/JSON shape this adapter recognises, so there
                is no per-row candidate to emit. A payload that parses but
                contains bad values is not this: emit the candidate as-is and
                let validation quarantine it with a reason, per above.
        """

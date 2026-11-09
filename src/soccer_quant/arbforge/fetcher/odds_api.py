"""The Odds API v4 client: odds and scores only. Read-only.

CLAUDE.md hard rules enforced here:

- The only host is `config.ODDS_API_BASE_URL`, a constant.
- The key travels in the `x-api-key` request header (the API accepts it
  there as well as in the `apiKey` query parameter), so it never appears
  in a URL. That also lets a network proxy inject the real key, so the
  process itself can run with a placeholder.
  It is never logged, and `redact_url` scrubs it from any URL this module
  surfaces (for example the response URL the transport reports back).
- The credit reserve is a hard stop: a paid call is refused with
  `CreditReserveError` if the last known `x-requests-remaining` (from this
  process, or seeded from the DB's last fetch) minus the call's cost would
  fall below the reserve.
- httpx logs request URLs (with the key) at INFO, so its loggers are capped
  at WARNING when a client is created.

Quota accounting follows the API's documented scheme (see the
`odds-api-ingest` skill). Every response carries `x-requests-remaining`,
`x-requests-used` and `x-requests-last`, and each is recorded per call.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import SecretStr

from soccer_quant.arbforge.config import ODDS_API_BASE_URL
from soccer_quant.core.exceptions import (
    ConfigurationError,
    ProviderFetchError,
    ProviderParseError,
    ProviderUnavailableError,
    RateLimitError,
)
from soccer_quant.data.providers.http import HttpClient

PROVIDER_ID = "the_odds_api"

_REDACTED = "REDACTED"


_TRANSPORT_LOGGERS = ("httpx", "httpcore")


def _quiet_transport_loggers() -> None:
    """httpx logs `HTTP Request: GET ...?apiKey=<key>` at INFO. Cap it."""
    for name in _TRANSPORT_LOGGERS:
        logger = logging.getLogger(name)
        # Explicit even when NOTSET: a root logger set to INFO later would leak.
        if logger.level < logging.WARNING:
            logger.setLevel(logging.WARNING)


class CreditReserveError(ProviderUnavailableError):
    """Refused to spend credits: the remaining quota is below the configured reserve."""


def redact_url(url: str) -> str:
    """Replace any `apiKey` query value with `REDACTED`."""
    parts = urlsplit(url)
    query = [
        (k, _REDACTED if k.lower() == "apikey" else v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
    ]
    return urlunsplit(parts._replace(query=urlencode(query, safe=",")))


def _int_header(headers: Mapping[str, str], name: str) -> int | None:
    raw = headers.get(name)
    if raw is None:
        return None
    try:
        return int(float(raw))
    except (ValueError, OverflowError):
        return None


@dataclass(frozen=True, slots=True)
class CreditUsage:
    used: int | None
    remaining: int | None
    last: int | None

    @classmethod
    def from_headers(cls, headers: Mapping[str, str]) -> CreditUsage:
        lowered = {k.lower(): v for k, v in headers.items()}
        return cls(
            used=_int_header(lowered, "x-requests-used"),
            remaining=_int_header(lowered, "x-requests-remaining"),
            last=_int_header(lowered, "x-requests-last"),
        )


@dataclass(frozen=True, slots=True)
class ApiResult:
    endpoint: str
    sport_key: str
    status_code: int
    payload: list[dict[str, Any]]
    usage: CreditUsage
    url: str
    """The request URL with the key redacted."""


class OddsApiClient:
    """Thin, budget-aware wrapper over an injected `HttpClient`."""

    def __init__(
        self,
        http: HttpClient,
        *,
        api_key: SecretStr,
        min_credits_reserve: int,
        known_remaining: int | None = None,
    ) -> None:
        """`known_remaining`: the last `credits_remaining` on record (the DB),
        so the reserve holds from the first call of a fresh process."""
        if not api_key.get_secret_value():
            raise ConfigurationError(
                "SOCCER_QUANT_ARBFORGE__ODDS_API_KEY is not set; put it in .env (never commit it)"
            )
        self._http = http
        self._api_key = api_key
        self._reserve = min_credits_reserve
        self._last_remaining: int | None = known_remaining
        _quiet_transport_loggers()

    @property
    def last_remaining(self) -> int | None:
        return self._last_remaining

    def _guard_budget(self, cost: int) -> None:
        remaining = self._last_remaining
        if remaining is not None and remaining - cost < self._reserve:
            raise CreditReserveError(
                f"credit reserve reached: {remaining} remaining - {cost} for this call < "
                f"reserve {self._reserve}; refusing further paid calls",
                provider_id=PROVIDER_ID,
            )

    def _get(self, endpoint: str, sport_key: str, path: str, params: dict[str, str]) -> ApiResult:
        url = f"{ODDS_API_BASE_URL}{path}"
        response = self._http.get(
            url, params=params, headers={"x-api-key": self._api_key.get_secret_value()}
        )
        usage = CreditUsage.from_headers(response.headers)
        if usage.remaining is not None:
            self._last_remaining = usage.remaining
        safe_url = redact_url(response.url)
        status = response.status_code
        if status == 401:
            raise ConfigurationError(f"The Odds API rejected the key (401) for {safe_url}")
        if status == 429:
            raise RateLimitError(
                f"The Odds API rate limit or quota hit (429) for {safe_url}",
                provider_id=PROVIDER_ID,
                retry_after_seconds=None,
            )
        if status >= 400:
            raise ProviderFetchError(f"HTTP {status} from {safe_url}", provider_id=PROVIDER_ID)
        try:
            payload = json.loads(response.content)
        except json.JSONDecodeError as exc:
            raise ProviderParseError(
                f"non-JSON body from {safe_url}", provider_id=PROVIDER_ID
            ) from exc
        if not isinstance(payload, list):
            raise ProviderParseError(
                f"expected a JSON list from {safe_url}", provider_id=PROVIDER_ID
            )
        return ApiResult(
            endpoint=endpoint,
            sport_key=sport_key,
            status_code=status,
            payload=payload,
            usage=usage,
            url=safe_url,
        )

    def get_odds(
        self, sport_key: str, *, markets: Sequence[str], bookmakers: Sequence[str]
    ) -> ApiResult:
        """Current pre-match odds for one sport, decimal format, ISO dates.

        Cost is about `len(markets) * ceil(len(bookmakers) / 10)` credits.
        """
        if not markets or not bookmakers:
            raise ValueError("markets and bookmakers must be non-empty")
        self._guard_budget(len(markets) * math.ceil(len(bookmakers) / 10))
        return self._get(
            "odds",
            sport_key,
            f"/sports/{sport_key}/odds",
            {
                "markets": ",".join(markets),
                "bookmakers": ",".join(bookmakers),
                "oddsFormat": "decimal",
                "dateFormat": "iso",
            },
        )

    def get_scores(self, sport_key: str, *, days_from: int = 3) -> ApiResult:
        """Recent completed and live scores, used to settle the paper ledger."""
        if not 1 <= days_from <= 3:
            raise ValueError("days_from must be in [1, 3]")
        self._guard_budget(2)  # scores with daysFrom cost 2 credits
        return self._get(
            "scores",
            sport_key,
            f"/sports/{sport_key}/scores",
            {"daysFrom": str(days_from), "dateFormat": "iso"},
        )

    def get_events(self, sport_key: str) -> ApiResult:
        """Upcoming events (ids, teams, kickoff). Free on The Odds API (no
        quota cost), so it is *not* blocked by the credit reserve."""
        return self._get("events", sport_key, f"/sports/{sport_key}/events", {"dateFormat": "iso"})

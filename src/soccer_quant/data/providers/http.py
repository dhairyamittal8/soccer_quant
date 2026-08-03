"""Shared HTTP fetch support for provider adapters.

Every adapter's `fetch_raw` needs the same three things: a transport call, a
`RawBatch` built from the response with its content hash derived, and the
provider-error translation `DataProvider.fetch_raw`'s contract requires
(`ProviderFetchError` for a transport or server failure, `RateLimitError` for
a 429). Centralising them here means an adapter's `fetch_raw` supplies a URL
and calls `fetch_raw_batch`, rather than reimplementing that translation per
vendor.

`HttpClient` stays a `Protocol` rather than exposing `httpx.Client` directly,
so adapter tests can substitute a fake with no network layer, and a future
transport change does not touch every adapter's call sites.

Retry, rate-limiting, and caching are deliberately absent here. Per
`ports.py`'s module docstring, those are cross-cutting policy applied
*around* an adapter by composition — a separate piece of work, not folded
into the fetch primitive.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, ConfigDict

from soccer_quant.core.exceptions import ProviderFetchError, RateLimitError
from soccer_quant.data.providers.ports import DatasetType, RawBatch
from soccer_quant.data.storage.ports import BronzeRepository


class HttpResponse(BaseModel):
    """The transport-level result of one HTTP call.

    Decoupled from httpx's own response type so `HttpClient` implementations
    don't leak a library-specific type into adapters, which only ever need
    status/content/headers/url. Header names are expected lower-cased,
    matching HTTP's case-insensitive semantics without requiring every caller
    to normalise again.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    status_code: int
    content: bytes
    headers: Mapping[str, str]
    url: str


@runtime_checkable
class HttpClient(Protocol):
    """What a provider adapter needs from a transport, and nothing more."""

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        """Perform a GET request.

        Args:
            headers: Request headers beyond whatever the client sends by
                default. Added for `understat.py` (M7): its endpoint 404s
                without `X-Requested-With: XMLHttpRequest`, a real
                requirement neither `football_data_co_uk.py` nor
                `clubelo.py` had — optional and additive, so every existing
                caller is unaffected.

        Raises:
            ProviderFetchError: The request could not complete at the
                transport level (connection failure, timeout, DNS failure).
                This is already the exception `DataProvider.fetch_raw`'s
                contract requires, so implementations should let it
                propagate rather than translating it again upstream.
        """


class HttpxClient:
    """`HttpClient` backed by `httpx`. The only implementation for now.

    `provider_id` is carried only to label `ProviderFetchError`s raised for
    transport failures; it plays no role in the request itself. `transport`
    is exposed so tests can substitute `httpx.MockTransport` instead of
    reaching into a private attribute.
    """

    def __init__(
        self,
        provider_id: str,
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._provider_id = provider_id
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        try:
            response = self._client.get(url, params=params, headers=headers)
        except httpx.RequestError as exc:
            raise ProviderFetchError(
                f"transport failure fetching {url}: {exc}",
                provider_id=self._provider_id,
            ) from exc
        return HttpResponse(
            status_code=response.status_code,
            content=response.content,
            headers={key.lower(): value for key, value in response.headers.items()},
            url=str(response.url),
        )

    def close(self) -> None:
        self._client.close()


def fetch_raw_batch(
    client: HttpClient,
    *,
    provider_id: str,
    dataset: DatasetType,
    url: str,
    params: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
) -> RawBatch:
    """Fetch one URL and wrap the response as a `RawBatch`.

    Applies the HTTP-status half of `DataProvider.fetch_raw`'s contract — a
    429 becomes `RateLimitError`, any other non-2xx becomes
    `ProviderFetchError`. Transport-level failures with no response at all
    are already raised as `ProviderFetchError` by `client.get`.
    `content_hash` is not computed here: `RawBatch` derives it itself on
    construction, which is what lets a stored payload prove its own
    integrity rather than trusting a value handed to it.
    """
    response = client.get(url, params=params, headers=headers)

    if response.status_code == 429:
        retry_after = response.headers.get("retry-after")
        raise RateLimitError(
            f"rate limited fetching {url}",
            provider_id=provider_id,
            retry_after_seconds=float(retry_after) if retry_after else None,
        )
    if response.status_code >= 400:
        raise ProviderFetchError(
            f"{response.status_code} fetching {url}",
            provider_id=provider_id,
        )

    return RawBatch(
        provider_id=provider_id,
        dataset=dataset,
        fetched_at=datetime.now(UTC),
        payload=response.content,
        request_meta={"url": response.url, "status_code": str(response.status_code)},
    )


def fetch_and_store(
    client: HttpClient,
    repository: BronzeRepository,
    *,
    provider_id: str,
    dataset: DatasetType,
    url: str,
    params: Mapping[str, str] | None = None,
) -> tuple[RawBatch, bool]:
    """Fetch one URL and persist the result to Bronze.

    Returns the batch together with whether it was newly stored — `False`
    for a `FULL_SNAPSHOT` re-fetch of bytes already held
    (`BronzeRepository.add`). Adapters and the ingestion pipeline both need
    that distinction, so it is threaded through here rather than discarded.
    """
    batch = fetch_raw_batch(
        client, provider_id=provider_id, dataset=dataset, url=url, params=params
    )
    newly_stored = repository.add(batch)
    return batch, newly_stored

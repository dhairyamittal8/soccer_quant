"""Tests for soccer_quant.data.providers.http.

Two layers are under test. `fetch_raw_batch`/`fetch_and_store` are tested
against a fake `HttpClient`, so the HTTP-status-to-exception translation and
the Bronze integration are verified without a network layer. `HttpxClient` is
tested separately, against `httpx.MockTransport`, to verify the one place a
real transport failure actually gets translated into `ProviderFetchError`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping

import httpx
import pytest

from soccer_quant.core.exceptions import ProviderFetchError, RateLimitError
from soccer_quant.data.providers.http import (
    HttpResponse,
    HttpxClient,
    fetch_and_store,
    fetch_raw_batch,
)
from soccer_quant.data.providers.ports import DatasetType, RawBatch

PROVIDER_ID = "football_data_co_uk"
URL = "https://www.football-data.co.uk/mmz4281/2526/E0.csv"
BODY = b"Date,HomeTeam,AwayTeam\n16/08/2025,Arsenal,Chelsea\n"


class FakeHttpClient:
    """An `HttpClient` returning a canned response, or raising a canned error."""

    def __init__(
        self, response: HttpResponse | None = None, *, raises: Exception | None = None
    ) -> None:
        self._response = response
        self._raises = raises
        self.calls: list[tuple[str, Mapping[str, str] | None, Mapping[str, str] | None]] = []

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        self.calls.append((url, params, headers))
        if self._raises is not None:
            raise self._raises
        assert self._response is not None
        return self._response


def response(
    *,
    status_code: int = 200,
    content: bytes = BODY,
    headers: Mapping[str, str] | None = None,
) -> HttpResponse:
    return HttpResponse(status_code=status_code, content=content, headers=headers or {}, url=URL)


class InMemoryBronzeRepository:
    """Minimal append-only fake matching `BronzeRepository`'s contract.

    Mirrors `tests/unit/data/storage/test_storage_ports.py`'s fake: keyed by
    (provider, dataset, content hash), so a `FULL_SNAPSHOT` re-fetch of
    unchanged bytes is reported as already held rather than stored again.
    """

    def __init__(self) -> None:
        self._batches: dict[tuple[str, DatasetType, str], RawBatch] = {}

    def add(self, batch: RawBatch) -> bool:
        key = (batch.provider_id, batch.dataset, batch.content_hash)
        if key in self._batches:
            return False
        self._batches[key] = batch
        return True

    def contains(self, provider_id: str, dataset: DatasetType, content_hash: str) -> bool:
        return (provider_id, dataset, content_hash) in self._batches

    def iter_batches(self, **_: object) -> Iterator[RawBatch]:
        return iter(self._batches.values())


class TestFetchRawBatch:
    def test_a_successful_fetch_becomes_a_raw_batch(self) -> None:
        client = FakeHttpClient(response())

        batch = fetch_raw_batch(
            client, provider_id=PROVIDER_ID, dataset=DatasetType.MATCH_RESULTS, url=URL
        )

        assert batch.provider_id == PROVIDER_ID
        assert batch.dataset is DatasetType.MATCH_RESULTS
        assert batch.payload == BODY
        assert client.calls == [(URL, None, None)]

    def test_the_content_hash_is_derived_from_the_payload(self) -> None:
        client = FakeHttpClient(response(content=b"exact bytes"))

        batch = fetch_raw_batch(
            client, provider_id=PROVIDER_ID, dataset=DatasetType.MATCH_RESULTS, url=URL
        )

        assert batch.content_hash == hashlib.sha256(b"exact bytes").hexdigest()

    def test_params_are_passed_through_to_the_client(self) -> None:
        client = FakeHttpClient(response())

        fetch_raw_batch(
            client,
            provider_id=PROVIDER_ID,
            dataset=DatasetType.MATCH_RESULTS,
            url=URL,
            params={"season": "2526"},
        )

        assert client.calls == [(URL, {"season": "2526"}, None)]

    def test_headers_are_passed_through_to_the_client(self) -> None:
        client = FakeHttpClient(response())

        fetch_raw_batch(
            client,
            provider_id=PROVIDER_ID,
            dataset=DatasetType.MATCH_RESULTS,
            url=URL,
            headers={"X-Requested-With": "XMLHttpRequest"},
        )

        assert client.calls == [(URL, None, {"X-Requested-With": "XMLHttpRequest"})]

    def test_a_429_becomes_a_rate_limit_error_carrying_retry_after(self) -> None:
        client = FakeHttpClient(response(status_code=429, headers={"retry-after": "30"}))

        with pytest.raises(RateLimitError) as excinfo:
            fetch_raw_batch(
                client, provider_id=PROVIDER_ID, dataset=DatasetType.MATCH_RESULTS, url=URL
            )

        assert excinfo.value.provider_id == PROVIDER_ID
        assert excinfo.value.retry_after_seconds == 30.0

    def test_a_429_without_retry_after_still_raises(self) -> None:
        client = FakeHttpClient(response(status_code=429))

        with pytest.raises(RateLimitError) as excinfo:
            fetch_raw_batch(
                client, provider_id=PROVIDER_ID, dataset=DatasetType.MATCH_RESULTS, url=URL
            )

        assert excinfo.value.retry_after_seconds is None

    def test_a_server_error_becomes_a_provider_fetch_error(self) -> None:
        client = FakeHttpClient(response(status_code=503))

        with pytest.raises(ProviderFetchError, match="503"):
            fetch_raw_batch(
                client, provider_id=PROVIDER_ID, dataset=DatasetType.MATCH_RESULTS, url=URL
            )

    def test_a_transport_failure_from_the_client_propagates_unwrapped(self) -> None:
        original = ProviderFetchError("connection reset", provider_id=PROVIDER_ID)
        client = FakeHttpClient(raises=original)

        with pytest.raises(ProviderFetchError) as excinfo:
            fetch_raw_batch(
                client, provider_id=PROVIDER_ID, dataset=DatasetType.MATCH_RESULTS, url=URL
            )

        assert excinfo.value is original


class TestFetchAndStore:
    def test_a_new_batch_is_fetched_and_stored(self) -> None:
        client = FakeHttpClient(response())
        repo = InMemoryBronzeRepository()

        batch, newly_stored = fetch_and_store(
            client, repo, provider_id=PROVIDER_ID, dataset=DatasetType.MATCH_RESULTS, url=URL
        )

        assert newly_stored is True
        assert repo.contains(PROVIDER_ID, DatasetType.MATCH_RESULTS, batch.content_hash)

    def test_a_full_snapshot_refetch_of_unchanged_bytes_is_reported_as_already_held(self) -> None:
        # The routine case for FULL_SNAPSHOT providers like football-data.co.uk,
        # which republish the whole season file on every fetch.
        client = FakeHttpClient(response(content=b"same bytes"))
        repo = InMemoryBronzeRepository()
        fetch_and_store(
            client, repo, provider_id=PROVIDER_ID, dataset=DatasetType.MATCH_RESULTS, url=URL
        )

        _, newly_stored = fetch_and_store(
            client, repo, provider_id=PROVIDER_ID, dataset=DatasetType.MATCH_RESULTS, url=URL
        )

        assert newly_stored is False

    def test_a_rate_limit_error_is_not_stored(self) -> None:
        client = FakeHttpClient(response(status_code=429))
        repo = InMemoryBronzeRepository()

        with pytest.raises(RateLimitError):
            fetch_and_store(
                client, repo, provider_id=PROVIDER_ID, dataset=DatasetType.MATCH_RESULTS, url=URL
            )

        assert list(repo.iter_batches()) == []


class TestHttpxClient:
    def test_a_successful_request_is_wrapped_as_an_http_response(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"payload", headers={"X-Test": "1"})

        client = HttpxClient(PROVIDER_ID, transport=httpx.MockTransport(handler))

        result = client.get(URL)

        assert result.status_code == 200
        assert result.content == b"payload"
        assert result.headers["x-test"] == "1"

    def test_headers_reach_the_underlying_request(self) -> None:
        received: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            received["x-requested-with"] = request.headers.get("x-requested-with", "")
            return httpx.Response(200, content=b"payload")

        client = HttpxClient(PROVIDER_ID, transport=httpx.MockTransport(handler))

        client.get(URL, headers={"X-Requested-With": "XMLHttpRequest"})

        assert received["x-requested-with"] == "XMLHttpRequest"

    def test_a_transport_failure_becomes_a_provider_fetch_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        client = HttpxClient(PROVIDER_ID, transport=httpx.MockTransport(handler))

        with pytest.raises(ProviderFetchError) as excinfo:
            client.get(URL)

        assert excinfo.value.provider_id == PROVIDER_ID

    def test_close_closes_the_underlying_client(self) -> None:
        client = HttpxClient(PROVIDER_ID)

        client.close()

        assert client._client.is_closed

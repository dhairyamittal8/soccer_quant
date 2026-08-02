"""Tests for soccer_quant.core.exceptions.

The hierarchy's job is to let a caller express a policy in one `except`
clause — "any provider failure degrades that provider, never the run" — so
these tests pin the grouping relationships that policy depends on. If a
future exception is added outside `ProviderError`, the failure-isolation
guarantee quietly stops covering it, and this suite is where that shows up.
"""

from __future__ import annotations

import pytest

from soccer_quant.core.exceptions import (
    ConfigurationError,
    DatasetVersionError,
    DomainError,
    ImmutabilityError,
    ProviderError,
    ProviderFetchError,
    ProviderParseError,
    ProviderUnavailableError,
    RateLimitError,
    RecordNotFoundError,
    SchemaError,
    SoccerQuantError,
    StorageError,
)

_PROVIDER_ERRORS = [
    ProviderFetchError,
    ProviderParseError,
    RateLimitError,
    ProviderUnavailableError,
]
_STORAGE_ERRORS = [RecordNotFoundError, ImmutabilityError, DatasetVersionError]


@pytest.mark.parametrize(
    "error_type",
    [
        ConfigurationError,
        DomainError,
        SchemaError,
        ProviderError,
        StorageError,
        *_PROVIDER_ERRORS,
        *_STORAGE_ERRORS,
    ],
)
def test_every_error_descends_from_the_root(error_type: type[SoccerQuantError]) -> None:
    # One root is what lets an entry point separate "failed in a way this
    # system understands" from "a bug escaped".
    assert issubclass(error_type, SoccerQuantError)


@pytest.mark.parametrize("error_type", _PROVIDER_ERRORS)
def test_provider_failures_are_catchable_as_one_group(
    error_type: type[ProviderError],
) -> None:
    # The pipeline's contract: one provider failing degrades that provider's
    # contribution and marks the data stale, rather than failing the run.
    # That policy is written as `except ProviderError`, so every provider
    # failure must land inside it.
    with pytest.raises(ProviderError):
        raise error_type("upstream problem")


@pytest.mark.parametrize("error_type", _STORAGE_ERRORS)
def test_storage_failures_are_catchable_as_one_group(
    error_type: type[StorageError],
) -> None:
    with pytest.raises(StorageError):
        raise error_type("storage problem")


def test_provider_errors_carry_the_provider_that_raised_them() -> None:
    # Without this, a log line saying "parse failed" is useless when six
    # adapters are running concurrently.
    error = ProviderParseError("column 'FTHG' missing", provider_id="football_data_co_uk")

    assert error.provider_id == "football_data_co_uk"


def test_provider_id_is_optional() -> None:
    assert ProviderFetchError("timeout").provider_id is None


def test_rate_limit_error_carries_the_providers_own_guidance() -> None:
    # Honouring a provider's stated retry window rather than guessing is how
    # a temporary limit stays temporary.
    error = RateLimitError("slow down", provider_id="understat", retry_after_seconds=30.0)

    assert error.retry_after_seconds == 30.0
    assert error.provider_id == "understat"


def test_rate_limit_retry_hint_is_optional() -> None:
    assert RateLimitError("slow down").retry_after_seconds is None


def test_provider_and_storage_errors_are_disjoint() -> None:
    # A storage failure must not be swallowed by a provider-degradation
    # handler: losing a write is not the same as losing a fetch, and it must
    # not be treated as "carry on with partial data".
    assert not issubclass(StorageError, ProviderError)
    assert not issubclass(ProviderError, StorageError)

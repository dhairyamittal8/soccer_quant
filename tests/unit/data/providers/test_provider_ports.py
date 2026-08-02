"""Tests for soccer_quant.data.providers.ports.

Two things are being verified. First, that the `DataProvider` Protocol is
actually satisfiable by a plausible multi-dataset adapter — the whole
justification for ADR-0008's single port is that one provider serving several
domains stays one object, so a fake proving that is the contract test the real
adapters will inherit in M3. Second, that `RawBatch` cannot misrepresent its
own payload, since Bronze integrity is what the replay guarantee rests on.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from soccer_quant.data.providers.ports import (
    CachePolicy,
    CandidateRecord,
    ComplianceFlag,
    DataProvider,
    DatasetType,
    FetchParams,
    ProviderTier,
    RateLimitPolicy,
    RawBatch,
    UpdatePattern,
)

FETCHED_AT = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)


class FakeMultiDatasetProvider:
    """A provider serving two domains — the shape ADR-0008 exists to support.

    football-data.co.uk serves fixtures *and* odds; FBref serves team *and*
    player statistics. Under one Protocol per domain this would have to be
    several classes sharing a session, a credential, and a rate-limit budget
    that the type system insisted were unrelated.
    """

    provider_id = "fake_provider"
    tier = ProviderTier.FREE
    compliance_flag = ComplianceFlag.REVIEW_REQUIRED
    supported_datasets = frozenset({DatasetType.FIXTURES, DatasetType.MATCH_ODDS_HISTORICAL})

    def rate_limit_policy(self, dataset: DatasetType) -> RateLimitPolicy:
        # Policy differing per dataset within one provider is the second half
        # of ADR-0008's argument.
        if dataset is DatasetType.MATCH_ODDS_HISTORICAL:
            return RateLimitPolicy(max_requests=1, per_seconds=5.0)
        return RateLimitPolicy(max_requests=10, per_seconds=1.0)

    def cache_policy(self, dataset: DatasetType) -> CachePolicy:
        return CachePolicy(cacheable=True, ttl_seconds=3600.0)

    def update_pattern(self, dataset: DatasetType) -> UpdatePattern:
        if dataset is DatasetType.MATCH_ODDS_HISTORICAL:
            return UpdatePattern.EVENT_STREAM
        return UpdatePattern.FULL_SNAPSHOT

    def fetch_raw(self, dataset: DatasetType, params: FetchParams) -> RawBatch:
        return RawBatch(
            provider_id=self.provider_id,
            dataset=dataset,
            fetched_at=FETCHED_AT,
            payload=b"Date,HomeTeam,AwayTeam\n2025-08-16,Arsenal,Chelsea\n",
        )

    def parse(self, raw: RawBatch) -> Sequence[CandidateRecord]:
        # Canonical *shape* — field names, not validated values. Whether
        # "Arsenal" resolves to a team and whether the date parses are the
        # validation layer's questions, and keeping them there is what lets a
        # malformed row be quarantined with a reason instead of aborting the
        # batch or being swallowed by a `try` in here.
        header, *rows = raw.payload.decode().strip().splitlines()
        columns = header.split(",")
        return [dict(zip(columns, row.split(","), strict=True)) for row in rows]


class TestProtocolConformance:
    def test_a_plausible_adapter_satisfies_the_port(self) -> None:
        provider: DataProvider = FakeMultiDatasetProvider()

        assert isinstance(provider, DataProvider)

    def test_one_provider_serves_several_datasets(self) -> None:
        provider: DataProvider = FakeMultiDatasetProvider()

        assert DatasetType.FIXTURES in provider.supported_datasets
        assert DatasetType.MATCH_ODDS_HISTORICAL in provider.supported_datasets

    def test_policy_varies_per_dataset_within_one_provider(self) -> None:
        provider: DataProvider = FakeMultiDatasetProvider()

        assert provider.update_pattern(DatasetType.FIXTURES) is UpdatePattern.FULL_SNAPSHOT
        assert (
            provider.update_pattern(DatasetType.MATCH_ODDS_HISTORICAL) is UpdatePattern.EVENT_STREAM
        )
        assert provider.rate_limit_policy(
            DatasetType.MATCH_ODDS_HISTORICAL
        ) != provider.rate_limit_policy(DatasetType.FIXTURES)

    def test_parse_emits_candidates_rather_than_validated_records(self) -> None:
        # The port returns canonical shape, not canonical records. An adapter
        # constructing models directly would raise on the first malformed row
        # with no way to report it — the row would either abort the batch or
        # be swallowed inside the adapter, and both lose the signal that a
        # provider is drifting.
        provider: DataProvider = FakeMultiDatasetProvider()

        candidates = provider.parse(provider.fetch_raw(DatasetType.FIXTURES, FetchParams()))

        assert list(candidates) == [
            {"Date": "2025-08-16", "HomeTeam": "Arsenal", "AwayTeam": "Chelsea"}
        ]

    def test_an_object_missing_a_method_does_not_satisfy_the_port(self) -> None:
        class Incomplete:
            provider_id = "incomplete"

        assert not isinstance(Incomplete(), DataProvider)


class TestRawBatch:
    def test_content_hash_is_derived_from_the_payload(self) -> None:
        batch = RawBatch(
            provider_id="fake",
            dataset=DatasetType.FIXTURES,
            fetched_at=FETCHED_AT,
            payload=b"some bytes",
        )

        assert len(batch.content_hash) == 64

    def test_identical_payloads_hash_identically(self) -> None:
        # This is what gives FULL_SNAPSHOT ingestion a cheap "has anything
        # changed" test without parsing.
        def batch(payload: bytes) -> RawBatch:
            return RawBatch(
                provider_id="fake",
                dataset=DatasetType.FIXTURES,
                fetched_at=FETCHED_AT,
                payload=payload,
            )

        assert batch(b"same").content_hash == batch(b"same").content_hash
        assert batch(b"same").content_hash != batch(b"different").content_hash

    def test_a_mismatched_hash_is_rejected(self) -> None:
        # A hash that can disagree with its bytes is worse than no hash, since
        # detecting exactly that disagreement is the point. This is what stops
        # an altered Bronze payload being silently re-admitted.
        with pytest.raises(ValidationError, match="does not match payload"):
            RawBatch(
                provider_id="fake",
                dataset=DatasetType.FIXTURES,
                fetched_at=FETCHED_AT,
                payload=b"some bytes",
                content_hash="0" * 64,
            )

    def test_a_matching_hash_round_trips(self) -> None:
        original = RawBatch(
            provider_id="fake",
            dataset=DatasetType.FIXTURES,
            fetched_at=FETCHED_AT,
            payload=b"some bytes",
        )

        assert RawBatch.model_validate(original.model_dump()) == original

    def test_bronze_records_are_frozen(self) -> None:
        batch = RawBatch(
            provider_id="fake",
            dataset=DatasetType.FIXTURES,
            fetched_at=FETCHED_AT,
            payload=b"some bytes",
        )

        with pytest.raises(ValidationError):
            batch.payload = b"tampered"  # type: ignore[misc]

    def test_fetch_time_must_be_timezone_aware(self) -> None:
        with pytest.raises(ValidationError, match="naive datetime"):
            RawBatch(
                provider_id="fake",
                dataset=DatasetType.FIXTURES,
                fetched_at=datetime(2026, 8, 2, 12, 0),
                payload=b"x",
            )


class TestPolicies:
    def test_rate_limit_derives_a_minimum_interval(self) -> None:
        policy = RateLimitPolicy(max_requests=2, per_seconds=10.0)

        assert policy.min_interval_seconds == 5.0

    def test_concurrency_defaults_to_serial(self) -> None:
        # Conservative on purpose: free sources answer parallel requests with
        # bans more often than with 429s, and a banned scraper costs far more
        # than a slow one.
        assert RateLimitPolicy(max_requests=1, per_seconds=1.0).max_concurrent == 1

    @pytest.mark.parametrize(
        ("max_requests", "per_seconds"),
        [(0, 1.0), (-1, 1.0), (1, 0.0), (1, -1.0)],
    )
    def test_a_nonsensical_rate_limit_is_rejected(
        self, max_requests: int, per_seconds: float
    ) -> None:
        with pytest.raises(ValidationError):
            RateLimitPolicy(max_requests=max_requests, per_seconds=per_seconds)

    def test_indefinite_caching_is_expressed_as_no_ttl(self) -> None:
        # Correct for genuinely immutable data — a completed season's results.
        assert CachePolicy().ttl_seconds is None

    def test_live_data_is_expressed_as_uncacheable(self) -> None:
        # Not as a short TTL: a cached quote served as current is a stale
        # price, and acting on one is worse than having no price.
        assert CachePolicy(cacheable=False).cacheable is False


class TestFetchParams:
    def test_an_unfiltered_fetch_is_the_default(self) -> None:
        params = FetchParams()

        assert params.entity_ids == ()
        assert params.competition_id is None

    def test_an_unknown_parameter_is_a_validation_error(self) -> None:
        # The reason this is a typed model rather than a dict: a caller's typo
        # must not be silently ignored, returning the entire dataset when a
        # filtered subset was intended.
        with pytest.raises(ValidationError):
            FetchParams(competiton_id="typo")  # type: ignore[call-arg]

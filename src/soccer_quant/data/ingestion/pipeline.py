"""Bronze-to-Silver ingestion: one function wiring a provider fetch through to
validated records and quarantine.

Deliberately one function, not a class or an orchestrator. Every piece of
state involved — the provider, the three repositories — already exists at
the call site; wrapping them in a class would only add a constructor that
does the same assignment `ingest`'s parameters do directly. A multi-provider
run loop with retry, rate limiting, and failure isolation across many
(provider, dataset) pairs is real future work (`ports.py`'s module
docstring), but is not this milestone's proving ground of one provider and
one competition — building it now would be exactly the over-engineering
docs/ARCHITECTURE.md §8.2 warns against.
"""

from __future__ import annotations

from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.providers.ports import DataProvider, DatasetType, FetchParams
from soccer_quant.data.schemas.envelope import CanonicalRecord
from soccer_quant.data.storage.ports import (
    BronzeRepository,
    QuarantineRepository,
    RecordRepository,
)
from soccer_quant.data.validation.boundary import ValidationOutcome, validate_records


def ingest[
    RecordT: CanonicalRecord
](
    provider: DataProvider,
    dataset: DatasetType,
    params: FetchParams,
    *,
    record_type: type[RecordT],
    bronze: BronzeRepository,
    records: RecordRepository[RecordT],
    quarantine: QuarantineRepository,
    ingested_at: UtcDatetime,
) -> ValidationOutcome[RecordT]:
    """Fetch one (provider, dataset), and carry it through to Silver.

    The full conveyor: `provider.fetch_raw` retrieves the payload, which is
    stored to Bronze unconditionally — `BronzeRepository.add`'s own
    idempotency (keyed on content hash) is what makes a `FULL_SNAPSHOT`
    provider's routine re-fetch of unchanged bytes cheap, so the pipeline
    does not need to know per-provider update semantics to avoid duplicate
    writes. `provider.parse` then maps those bytes to candidates in canonical
    *shape*; `CanonicalRecord.ingested_at` has no source column on any
    provider, so it is stamped onto every candidate here rather than by
    `parse`, which must stay pure and cannot consult the clock. The stamped
    candidates are then handed to `validate_records`, which partitions them
    into what reaches Silver and what is quarantined with a reason.

    Args:
        ingested_at: When this system is learning these facts. Stamped onto
            every candidate as `CanonicalRecord.ingested_at`, and passed to
            `validate_records` as `quarantined_at` for whatever is rejected —
            the two are the same instant here, since a candidate is either
            accepted or quarantined at the moment this ingestion run
            processes it. Passed in rather than read from the clock so that
            re-running ingestion against an unchanged Bronze payload
            reproduces identical output, not new timestamps a few
            milliseconds later.

    Returns:
        The validation outcome, so a caller can inspect or log
        `rejection_rate` without re-deriving it from the repositories.

    Raises:
        ProviderFetchError, RateLimitError, ProviderUnavailableError: Per
            `DataProvider.fetch_raw`'s contract. Not caught here — a single
            (provider, dataset) call has no other provider's contribution to
            protect by isolating the failure, so there is nothing this
            function can usefully do besides let it propagate.
        ProviderParseError: Per `DataProvider.parse`'s contract, for a
            payload that cannot be interpreted at all.
    """
    batch = provider.fetch_raw(dataset, params)
    bronze.add(batch)

    candidates = provider.parse(batch)
    stamped = [{**candidate, "ingested_at": ingested_at} for candidate in candidates]
    outcome = validate_records(
        record_type,
        stamped,
        provider_id=provider.provider_id,
        dataset=dataset,
        quarantined_at=ingested_at,
        source_content_hash=batch.content_hash,
    )

    records.add_all(outcome.accepted)
    quarantine.add_all(outcome.quarantined)
    return outcome

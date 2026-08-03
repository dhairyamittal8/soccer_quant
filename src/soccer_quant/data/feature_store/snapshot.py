"""Publishing Gold snapshots: idempotent dataset-version registration, and
the lineage query that backs `DatasetVersion.source_content_hashes`.

Two ideas, each already established elsewhere in this system and applied
here rather than reinvented:

**Lineage as a query, not a stored link.** Nothing on `CanonicalRecord`
retains the Bronze `content_hash` that produced it — only a *quarantined*
candidate does (`QuarantinedRecord.source_content_hash`), since a rejected
row is exactly the case where "which payload produced this" is the useful
question. For an accepted Gold snapshot, `collect_lineage` instead asks
Bronze what it currently holds for the (provider, dataset) pairs the
snapshot was built from — coarser than a row-level link, but it costs no
schema change to `CanonicalRecord` and answers the question ADR-0005's own
audit-trail rationale cares about: which vendor responses this snapshot
could have been built from.

**Idempotent publish, matching Bronze/Silver's own write contract.**
`RecordRepository.add_all` and `BronzeRepository.add` both treat re-writing
unchanged content as a no-op rather than a new fact. `publish_snapshot`
applies the same rule one layer up: rebuilding Gold from unchanged Silver
produces the same `row_count` and the same lineage, and minting a new
`version_id` for that would make "which version is current" churn on every
routine rebuild instead of only on an actual data change.
"""

from __future__ import annotations

from collections.abc import Sequence

from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.providers.ports import DatasetType
from soccer_quant.data.storage.ports import (
    BronzeRepository,
    DatasetVersion,
    DatasetVersionRepository,
)


def collect_lineage(
    bronze: BronzeRepository,
    *,
    provider_ids: Sequence[str],
    datasets: Sequence[DatasetType],
) -> tuple[str, ...]:
    """Content hashes of every Bronze payload behind a (provider, dataset) pair.

    Sorted so that two calls over the same Bronze contents produce identical
    output regardless of iteration order — `publish_snapshot`'s idempotency
    check compares this against a previously registered snapshot's own
    `source_content_hashes`, and an order-dependent result would make an
    unchanged rebuild look like a change.
    """
    hashes: set[str] = set()
    for provider_id in provider_ids:
        for dataset in datasets:
            for batch in bronze.iter_batches(provider_id=provider_id, dataset=dataset):
                hashes.add(batch.content_hash)
    return tuple(sorted(hashes))


def publish_snapshot(
    versions: DatasetVersionRepository,
    *,
    dataset_name: str,
    version_id: str,
    schema_version: str,
    row_count: int,
    source_content_hashes: Sequence[str],
    created_at: UtcDatetime,
) -> DatasetVersion:
    """Register a new Gold snapshot, or return the current one unchanged.

    Args:
        version_id: Identifier for the snapshot *if* one is actually
            registered. Ignored, along with `created_at`, when the content
            matches the current `latest(dataset_name)` — see the module
            docstring on why a routine rebuild must not mint a new version.

    Returns:
        The newly registered snapshot, or the pre-existing `latest()` one
        if nothing about the content changed.
    """
    latest = versions.latest(dataset_name)
    if (
        latest is not None
        and latest.row_count == row_count
        and set(latest.source_content_hashes) == set(source_content_hashes)
    ):
        return latest

    version = DatasetVersion(
        version_id=version_id,
        dataset_name=dataset_name,
        created_at=created_at,
        schema_version=schema_version,
        row_count=row_count,
        source_content_hashes=tuple(source_content_hashes),
    )
    versions.register(version)
    return version

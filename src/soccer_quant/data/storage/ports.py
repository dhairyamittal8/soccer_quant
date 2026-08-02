"""Storage ports: what persistence must offer, independent of what provides it.

No DuckDB, no Parquet, no Postgres appears here or anywhere else in Milestone
2. The concrete backends land with the milestone that first has real data to
persist (ADR-0005), and defining the interfaces first is what lets ingestion
and the feature store be written against a stable contract before any of them
exists.

Three ideas shape these interfaces, and each is a guarantee expressed as an
absence rather than a rule.

**Immutability is enforced by omission.** `BronzeRepository` has no update and
no delete. Not "must not be called" — not present. A Bronze payload that can
be edited makes every historical claim the system makes unverifiable, and the
cheapest way to guarantee that is to give callers no way to try.

**Point-in-time is the shape of the query, not an extra filter.** Reads take a
`known_at` cutoff and return what was known then. Making it a parameter of
every read means the awkward case is reconstructing history *without* it,
rather than the reverse — which is the right way round, because the failure
mode being designed against is someone forgetting the cutoff, not someone
adding one by mistake.

**Idempotent writes.** Canonical IDs are derived from natural keys precisely
so that re-ingesting the same fact is a no-op. The write contract makes that
explicit, and — importantly — distinguishes a harmless repeat from a genuine
conflict, since two different records claiming one identity is corruption
rather than duplication.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import datetime
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.providers.ports import DatasetType, RawBatch
from soccer_quant.data.schemas.envelope import CanonicalRecord
from soccer_quant.data.validation.boundary import QuarantinedRecord, QuarantineReason


@runtime_checkable
class BronzeRepository(Protocol):
    """Append-only storage for exactly what providers returned.

    The audit anchor and the replay source. Deliberately offers no way to
    modify or remove a stored payload: if a parser bug is found six months
    later, Silver and Gold are rebuilt from what is here, and that is only
    meaningful if what is here is provably what arrived.
    """

    def add(self, batch: RawBatch) -> bool:
        """Store a raw payload, if it is not already stored.

        Returns:
            True if the payload was newly stored; False if an identical
            payload (same provider, dataset, and content hash) was already
            present.

        The boolean is not incidental. `FULL_SNAPSHOT` providers republish an
        entire season on every fetch, so most fetches return bytes already
        held; the return value lets ingestion skip the parse and the
        downstream write without having to compare payloads itself.
        """

    def contains(self, provider_id: str, dataset: DatasetType, content_hash: str) -> bool:
        """Whether this exact payload has already been stored."""

    def iter_batches(
        self,
        *,
        provider_id: str | None = None,
        dataset: DatasetType | None = None,
        fetched_from: datetime | None = None,
        fetched_until: datetime | None = None,
    ) -> Iterator[RawBatch]:
        """Replay stored payloads, oldest first.

        Ordered by fetch time because replay must reproduce the sequence in
        which facts arrived. Rebuilding Silver by processing payloads in an
        arbitrary order would let a correction be applied before the record it
        corrects, producing a Silver state that never actually existed.

        Returns an iterator rather than a list: a full Bronze replay spans
        every payload ever fetched, and materialising that is unnecessary when
        every caller streams it.
        """


@runtime_checkable
class RecordRepository[RecordT: CanonicalRecord](Protocol):
    """Storage for validated canonical records of one entity type — Silver.

    Generic over the record type so that a `RecordRepository[Fixture]` and a
    `RecordRepository[OddsQuote]` are distinct types. Without that, every read
    would return `CanonicalRecord` and every caller would immediately narrow
    it back down by hand — reintroducing precisely the unchecked assumption
    the canonical schemas exist to remove.
    """

    def add_all(self, records: Iterable[RecordT]) -> int:
        """Store records, ignoring re-fetches of unchanged facts.

        Returns:
            How many records were newly stored.

        Raises:
            ImmutabilityError: If a record is not content-equal
                (`CanonicalRecord.content_equals`) to one already stored
                under the same canonical ID *and* `record_version`.

        The distinction is the whole contract, and it is deliberately a
        content comparison, not a structural one. Re-ingesting an identical
        *fact* is expected — deterministic IDs exist to make it a no-op —
        and is silently absorbed even when its provenance envelope
        (`sources[].retrieved_at`, `ingested_at`) differs from what is
        already stored, since that is exactly what a routine re-fetch of an
        unchanged row looks like for a `FULL_SNAPSHOT` provider republishing
        its whole dataset on every run. Comparing every field, including
        that envelope, would treat every such re-fetch as a conflict and
        make idempotent re-ingestion impossible for the provider shape the
        system is explicitly designed around (`DATA_LAYER_DESIGN.md` §8).

        A genuine *content* conflict is different: two records claiming one
        identity at one version with substantively different values is
        corruption, not duplication — one of them is wrong, and quietly
        keeping either would propagate the wrong one into every join
        downstream. A real correction is a *new* `record_version`, stored
        alongside rather than replacing its predecessor.
        """

    def get(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT | None:
        """Fetch one record as it was known at a point in time.

        Args:
            canonical_id: The record to fetch.
            known_at: Return the newest version whose `ingested_at` is at or
                before this instant — "what did we believe then". `None`
                means everything known now, which is correct for live
                pipelines and wrong for anything reconstructing history.

        Returns:
            The record, or `None` if it does not exist or was not yet known.

        Returns `None` rather than raising, because absence is a normal
        outcome here: asking what we knew about a fixture before we had heard
        of it is a reasonable question with a reasonable answer.
        """

    def require(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT:
        """Fetch one record, failing loudly if it does not exist or is not yet known.

        Raises:
            RecordNotFoundError: If no record exists at `canonical_id`, or
                none did as of `known_at`.

        The variant for callers that cannot proceed without the record — most
        importantly, joins that treat a canonical ID as a foreign key. A
        dangling reference resolved via `get()` and left as `None` becomes a
        silent null join two steps later; resolved via `require()`, it fails
        at the point the broken reference was actually found. Mirrors
        `DatasetVersionRepository.require()`.
        """

    def iter_records(self, *, known_at: datetime | None = None) -> Iterator[RecordT]:
        """Stream every record as known at a point in time.

        Yields the newest version of each record at or before `known_at`,
        never more than one version of the same canonical ID — a caller
        receiving two versions of one entity would double-count it in any
        aggregate, and that error is invisible in the result.
        """


@runtime_checkable
class QuarantineRepository(Protocol):
    """Storage for candidates that failed boundary validation.

    A store rather than a log line, because the two questions asked of
    quarantine are "how much is being rejected, by whom, and why" — which
    needs aggregation — and "what exactly did the adapter produce" — which
    needs the record itself. Neither is answerable from a log message someone
    has to go looking for.
    """

    def add_all(self, records: Iterable[QuarantinedRecord]) -> int:
        """Store quarantined records. Returns how many were stored."""

    def iter_records(
        self,
        *,
        provider_id: str | None = None,
        dataset: DatasetType | None = None,
        reason: QuarantineReason | None = None,
    ) -> Iterator[QuarantinedRecord]:
        """Stream quarantined records, narrowed by attribution.

        Filtering by provider and reason is the shape of the actual
        investigation: a spike in `MISSING_FIELD` from one provider means that
        adapter needs maintenance, and the records themselves show which field.
        """

    def count(
        self,
        *,
        provider_id: str | None = None,
        dataset: DatasetType | None = None,
        reason: QuarantineReason | None = None,
    ) -> int:
        """How many records match, without materialising them.

        The monitoring path. Rejection counts are checked far more often than
        rejection contents, and a check that has to load every quarantined
        payload to count them will stop being run.
        """


class DatasetVersion(BaseModel):
    """An immutable, named snapshot of a Gold dataset.

    The unit of reproducibility. A training run, a backtest, and a live
    prediction all record which version they consumed, so any of them can be
    re-executed against exactly the data it originally saw
    (docs/ARCHITECTURE.md §8.8).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    version_id: str = Field(min_length=1)
    dataset_name: str = Field(min_length=1)
    created_at: UtcDatetime
    schema_version: str = Field(min_length=1)
    """The canonical schema revision this snapshot was built under.

    Recorded because a snapshot outlives the code that produced it: reading a
    two-year-old dataset with today's schema requires knowing which schema it
    was written with, and inferring that from the data is guesswork.
    """

    row_count: int = Field(ge=0)
    source_content_hashes: tuple[str, ...] = ()
    """Bronze payloads that contributed to this snapshot.

    What makes lineage a query rather than an archaeology project: given a
    dataset version, the exact provider responses behind it are enumerable,
    and given a Bronze payload, every snapshot it influenced is findable.
    """


@runtime_checkable
class DatasetVersionRepository(Protocol):
    """The registry of Gold snapshots — metadata, not data.

    Lives in Postgres rather than alongside the Parquet it describes
    (ADR-0005): it is small, relational, transactional, and the thing that
    must stay consistent if anything does.
    """

    def register(self, version: DatasetVersion) -> None:
        """Record a newly published snapshot.

        Raises:
            ImmutabilityError: If a different snapshot is already registered
                under this `version_id`. A version identifier that can be
                reused points two runs at different data while both claim
                reproducibility — the exact failure this registry exists to
                prevent.
        """

    def get(self, version_id: str) -> DatasetVersion | None:
        """Look up a snapshot, or `None` if there is no such version."""

    def require(self, version_id: str) -> DatasetVersion:
        """Look up a snapshot, failing loudly if it is absent.

        Raises:
            DatasetVersionError: If no such version is registered.

        The variant for callers that cannot proceed without it — a backtest
        pinned to a version that no longer exists must stop, not silently
        fall back to whatever is available.
        """

    def latest(self, dataset_name: str) -> DatasetVersion | None:
        """The most recently created snapshot of a dataset.

        For live pipelines, which legitimately want current data.

        **Not for backtests or training runs.** A run that resolves "latest"
        at execution time is not reproducible: re-running it tomorrow reads
        different data and produces a different answer, with nothing in its
        output indicating that anything changed. Those callers resolve a
        version once, record it, and use `require` thereafter.
        """

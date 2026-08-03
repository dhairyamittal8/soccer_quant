"""DuckDB-over-Parquet backends for the analytical medallion zones.

ADR-0005: Parquet is the storage format across bronze/silver, DuckDB is the
in-process query engine over it, and neither needs a running server. Every
repository here is therefore stateless between calls — each method opens a
short-lived DuckDB connection, reads or writes the Parquet files under its
directory, and closes it — rather than holding a long-lived database file of
its own to keep consistent.

Two serialization strategies are used, deliberately different:

- **Bronze** (`RawBatch`) stores `payload` as a native binary column. The
  payload is a provider's raw, possibly non-UTF-8 bytes (see
  `football_data_co_uk.py`'s cp1252 fallback), and `RawBatch`'s default JSON
  encoding for `bytes` is not binary-safe — round-tripping through it would
  risk corrupting exactly the payloads Bronze exists to preserve byte-for-byte.
- **Silver and quarantine** (`CanonicalRecord`, `QuarantinedRecord`) store the
  whole record as one `model_dump_json()` column, plus a handful of indexed
  columns for filtering. Every field on these models is JSON-safe by schema
  design, so this is simpler than mapping each entity type's fields onto its
  own Parquet schema, and it means a new entity type needs no change here.

Every write lands as one new Parquet file per call (never a row appended into
an existing file — Parquet files are not designed for that), written to a
temp path and renamed atomically so a crash mid-write cannot leave a partial
file for a later read to pick up.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb

from soccer_quant.core.exceptions import ImmutabilityError, RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.data.providers.ports import DatasetType, RawBatch
from soccer_quant.data.schemas.envelope import CanonicalRecord
from soccer_quant.data.validation.boundary import QuarantinedRecord, QuarantineReason


def _write_parquet(
    directory: Path, columns: Mapping[str, str], rows: list[tuple[object, ...]]
) -> None:
    """Write `rows` as one new Parquet file under `directory`, atomically.

    `columns` maps column name to its DuckDB type; `rows` supplies values in
    that same column order. A fresh in-memory DuckDB connection is used purely
    as the Parquet writer — no state persists between calls.
    """
    directory.mkdir(parents=True, exist_ok=True)
    final_path = directory / f"part-{uuid4().hex}.parquet"
    tmp_path = final_path.with_suffix(".parquet.tmp")
    column_defs = ", ".join(f"{name} {duck_type}" for name, duck_type in columns.items())
    placeholders = ", ".join("?" for _ in columns)
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE batch ({column_defs})")
        con.executemany(f"INSERT INTO batch VALUES ({placeholders})", rows)
        con.execute(f"COPY batch TO '{tmp_path.as_posix()}' (FORMAT PARQUET)")
    tmp_path.replace(final_path)


def _read_parquet(
    directory: Path,
    select: str,
    *,
    where: str = "",
    params: Iterable[object] = (),
    recursive: bool = False,
) -> list[tuple[Any, ...]]:
    """Query every Parquet file under `directory`, or `[]` if none exist yet.

    DuckDB's `read_parquet` raises on an empty glob rather than returning no
    rows, so the empty case is short-circuited here instead of letting every
    caller re-derive the same check. `recursive` is for Bronze, whose files
    live two directories deep (`{provider_id}/{dataset}/{content_hash}.parquet`)
    rather than directly under `directory`.
    """
    pattern = "**/*.parquet" if recursive else "*.parquet"
    if not any(directory.glob(pattern)):
        return []
    glob = (directory / pattern).as_posix()
    query = f"SELECT {select} FROM read_parquet('{glob}')"
    if where:
        query += f" WHERE {where}"
    with duckdb.connect() as con:
        return con.execute(query, list(params)).fetchall()


class DuckDbParquetBronzeRepository:
    """`BronzeRepository` over one Parquet file per stored payload.

    Filed at `{root}/{provider_id}/{dataset}/{content_hash}.parquet`: the path
    itself is the idempotency check (`add` and `contains` are a file-existence
    test), and a `FULL_SNAPSHOT` provider's routine re-fetch of unchanged bytes
    costs a stat, not a write.
    """

    def __init__(self, root: Path) -> None:
        self._root = root

    def _path_for(self, provider_id: str, dataset: DatasetType, content_hash: str) -> Path:
        return self._root / provider_id / dataset.value / f"{content_hash}.parquet"

    def add(self, batch: RawBatch) -> bool:
        path = self._path_for(batch.provider_id, batch.dataset, batch.content_hash)
        if path.exists():
            return False
        # Written directly to the content-addressed path rather than through
        # `_write_parquet`: that helper mints a random filename for the
        # batch-file case, which has nothing to rename onto here — the
        # content hash *is* the filename Bronze needs.
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(".parquet.tmp")
        with duckdb.connect() as con:
            con.execute(
                "CREATE TABLE batch (provider_id VARCHAR, dataset VARCHAR, "
                "fetched_at TIMESTAMPTZ, payload BLOB, content_hash VARCHAR, "
                "request_meta VARCHAR)"
            )
            con.execute(
                "INSERT INTO batch VALUES (?, ?, ?, ?, ?, ?)",
                [
                    batch.provider_id,
                    batch.dataset.value,
                    batch.fetched_at,
                    batch.payload,
                    batch.content_hash,
                    json.dumps(dict(batch.request_meta)),
                ],
            )
            con.execute(f"COPY batch TO '{tmp_path.as_posix()}' (FORMAT PARQUET)")
        tmp_path.replace(path)
        return True

    def contains(self, provider_id: str, dataset: DatasetType, content_hash: str) -> bool:
        return self._path_for(provider_id, dataset, content_hash).exists()

    def iter_batches(
        self,
        *,
        provider_id: str | None = None,
        dataset: DatasetType | None = None,
        fetched_from: datetime | None = None,
        fetched_until: datetime | None = None,
    ) -> Iterator[RawBatch]:
        conditions = []
        params: list[object] = []
        if provider_id is not None:
            conditions.append("provider_id = ?")
            params.append(provider_id)
        if dataset is not None:
            conditions.append("dataset = ?")
            params.append(dataset.value)
        if fetched_from is not None:
            conditions.append("fetched_at >= ?")
            params.append(fetched_from)
        if fetched_until is not None:
            conditions.append("fetched_at <= ?")
            params.append(fetched_until)

        rows = _read_parquet(
            self._root,
            "provider_id, dataset, fetched_at, payload, content_hash, request_meta",
            where=" AND ".join(conditions),
            params=params,
            recursive=True,
        )
        for provider_id_, dataset_, fetched_at, payload, content_hash, request_meta in sorted(
            rows, key=lambda row: row[2]
        ):
            yield RawBatch(
                provider_id=provider_id_,
                dataset=DatasetType(dataset_),
                fetched_at=fetched_at,
                payload=bytes(payload),
                content_hash=content_hash,
                request_meta=json.loads(request_meta),
            )


class DuckDbParquetRecordRepository[RecordT: CanonicalRecord]:
    """`RecordRepository[RecordT]` over Parquet, one directory per entity type.

    Constructed with `record_type` because that is what turns a stored JSON
    payload back into a real `RecordT` instance, and what names the
    directory (`entity_type.value`) records of this type live under.
    """

    def __init__(self, root: Path, record_type: type[RecordT]) -> None:
        self._dir = root / record_type.entity_type.value
        self._record_type = record_type

    def _existing_by_key(
        self, canonical_ids: set[CanonicalId]
    ) -> dict[tuple[CanonicalId, int], RecordT]:
        # Only ever called from `add_all` with the canonical IDs of a
        # non-empty batch, so `canonical_ids` is never empty here — an empty
        # `IN ()` clause would be invalid SQL, not a case this needs to
        # handle gracefully.
        placeholders = ", ".join("?" for _ in canonical_ids)
        rows = _read_parquet(
            self._dir,
            "payload",
            where=f"canonical_id IN ({placeholders})",
            params=[str(cid) for cid in canonical_ids],
        )
        existing: dict[tuple[CanonicalId, int], RecordT] = {}
        for (payload,) in rows:
            record = self._record_type.model_validate_json(payload)
            existing[(record.canonical_id, record.record_version)] = record
        return existing

    def add_all(self, records: Iterable[RecordT]) -> int:
        records = list(records)
        if not records:
            return 0

        existing = self._existing_by_key({record.canonical_id for record in records})
        to_write: list[RecordT] = []
        for record in records:
            key = (record.canonical_id, record.record_version)
            prior = existing.get(key)
            if prior is not None:
                if not prior.content_equals(record):
                    raise ImmutabilityError(
                        f"{record.canonical_id} v{record.record_version} is already "
                        "stored with different contents; a correction must be a new "
                        "record_version"
                    )
                continue
            existing[key] = record
            to_write.append(record)

        if to_write:
            _write_parquet(
                self._dir,
                {
                    "canonical_id": "VARCHAR",
                    "record_version": "BIGINT",
                    "ingested_at": "TIMESTAMPTZ",
                    "payload": "VARCHAR",
                },
                [
                    (str(r.canonical_id), r.record_version, r.ingested_at, r.model_dump_json())
                    for r in to_write
                ],
            )
        return len(to_write)

    def _newest_matching(
        self, canonical_id: CanonicalId, *, known_at: datetime | None
    ) -> RecordT | None:
        conditions = ["canonical_id = ?"]
        params: list[object] = [str(canonical_id)]
        if known_at is not None:
            conditions.append("ingested_at <= ?")
            params.append(known_at)
        rows = _read_parquet(
            self._dir,
            "payload, record_version, ingested_at",
            where=" AND ".join(conditions),
            params=params,
        )
        if not rows:
            return None
        payload, _, _ = max(rows, key=lambda row: (row[1], row[2]))
        return self._record_type.model_validate_json(payload)

    def get(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT | None:
        return self._newest_matching(canonical_id, known_at=known_at)

    def require(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT:
        record = self.get(canonical_id, known_at=known_at)
        if record is None:
            raise RecordNotFoundError(f"no record known for {canonical_id!r} as of {known_at!r}")
        return record

    def iter_records(self, *, known_at: datetime | None = None) -> Iterator[RecordT]:
        conditions = []
        params: list[object] = []
        if known_at is not None:
            conditions.append("ingested_at <= ?")
            params.append(known_at)
        rows = _read_parquet(
            self._dir,
            "canonical_id, record_version, ingested_at, payload",
            where=" AND ".join(conditions),
            params=params,
        )
        # Sorted ascending by (record_version, ingested_at) so the last write
        # per canonical ID in the loop below is always the newest one —
        # deterministic regardless of the order `read_parquet` returns rows
        # in, rather than a manual per-row comparison.
        ordered = sorted(rows, key=lambda row: (row[0], row[1], row[2]))
        newest: dict[str, str] = {}
        for canonical_id, _, _, payload in ordered:
            newest[canonical_id] = payload
        for payload in newest.values():
            yield self._record_type.model_validate_json(payload)


class DuckDbParquetQuarantineRepository:
    """`QuarantineRepository` over Parquet.

    Not one of ADR-0005's named Postgres workloads (crosswalk, registries,
    experiment runs, capital-affecting records) and not bulk match/odds
    volume either — but its access pattern is a columnar scan-and-count over
    a growing, append-only set of records, which is what DuckDB-over-Parquet
    is for, so it is placed here rather than in the metadata store.
    """

    def __init__(self, root: Path) -> None:
        self._dir = root

    def add_all(self, records: Iterable[QuarantinedRecord]) -> int:
        records = list(records)
        if not records:
            return 0
        _write_parquet(
            self._dir,
            {
                "provider_id": "VARCHAR",
                "dataset": "VARCHAR",
                "reason": "VARCHAR",
                "quarantined_at": "TIMESTAMPTZ",
                "payload": "VARCHAR",
            },
            [
                (
                    r.provider_id,
                    r.dataset.value,
                    r.reason.value,
                    r.quarantined_at,
                    r.model_dump_json(),
                )
                for r in records
            ],
        )
        return len(records)

    def _query(
        self,
        select: str,
        *,
        provider_id: str | None,
        dataset: DatasetType | None,
        reason: QuarantineReason | None,
    ) -> list[tuple[Any, ...]]:
        conditions = []
        params: list[object] = []
        if provider_id is not None:
            conditions.append("provider_id = ?")
            params.append(provider_id)
        if dataset is not None:
            conditions.append("dataset = ?")
            params.append(dataset.value)
        if reason is not None:
            conditions.append("reason = ?")
            params.append(reason.value)
        return _read_parquet(self._dir, select, where=" AND ".join(conditions), params=params)

    def iter_records(
        self,
        *,
        provider_id: str | None = None,
        dataset: DatasetType | None = None,
        reason: QuarantineReason | None = None,
    ) -> Iterator[QuarantinedRecord]:
        rows = self._query("payload", provider_id=provider_id, dataset=dataset, reason=reason)
        for (payload,) in rows:
            yield QuarantinedRecord.model_validate_json(payload)

    def count(
        self,
        *,
        provider_id: str | None = None,
        dataset: DatasetType | None = None,
        reason: QuarantineReason | None = None,
    ) -> int:
        rows = self._query("COUNT(*)", provider_id=provider_id, dataset=dataset, reason=reason)
        return int(rows[0][0]) if rows else 0

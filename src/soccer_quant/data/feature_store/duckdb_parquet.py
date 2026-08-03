"""DuckDB-over-Parquet Gold storage: the concrete `FeatureStore` (§5.6).

One store instance is bound to one `(feature_set, feature_set_version)` —
mirroring `PointInTimeView` binding one `as_of` — because `get_features`'s
signature (`ports.py`) takes no feature-set parameter: per §5.6, a feature
*definition* is what is named and versioned, so the natural unit of "a
queryable feature store" is one definition's own store, not a store
spanning every definition ever registered.

Partitioning follows the scheme `duckdb_parquet.py` (ADR-0005) already
established for bronze and silver, extended for Gold's own shape: bronze
partitions by `provider/dataset`, silver by `entity_type`, and Gold here by
`feature_set/feature_set_version` — the directory a store instance owns.
Within it, `write_frame` appends one new Parquet file per published
snapshot, exactly as Bronze appends one file per batch; `get_features`
reads every file in that directory (already pruned to just this feature
set by the directory boundary, no `WHERE` needed for it) and selects the
newest snapshot at or before the requested `as_of` — "newest version wins,"
the same rule `DuckDbParquetRecordRepository` already applies to Silver.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb

from soccer_quant.core.exceptions import ImmutabilityError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.feature_store.ports import FeatureFrame, FeatureRow

_COLUMNS = {"entity_id": "VARCHAR", "as_of": "TIMESTAMPTZ", "values_json": "VARCHAR"}


def _write_parquet(directory: Path, rows: list[tuple[Any, ...]]) -> None:
    """Write `rows` as one new Parquet file under `directory`, atomically.

    Deliberately not shared with `storage/duckdb_parquet.py`: that helper is
    generic over caller-supplied columns, and reusing it here would mean
    exporting a private implementation detail of an unrelated module for
    one call site. This version is fixed to `_COLUMNS`, the only shape a
    Gold snapshot file ever has.
    """
    directory.mkdir(parents=True, exist_ok=True)
    final_path = directory / f"part-{uuid4().hex}.parquet"
    tmp_path = final_path.with_suffix(".parquet.tmp")
    column_defs = ", ".join(f"{name} {duck_type}" for name, duck_type in _COLUMNS.items())
    placeholders = ", ".join("?" for _ in _COLUMNS)
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE snapshot ({column_defs})")
        con.executemany(f"INSERT INTO snapshot VALUES ({placeholders})", rows)
        con.execute(f"COPY snapshot TO '{tmp_path.as_posix()}' (FORMAT PARQUET)")
    tmp_path.replace(final_path)


def _read_parquet(directory: Path) -> list[tuple[Any, ...]]:
    """Every row in every Parquet file under `directory`, or `[]` if none exist."""
    if not any(directory.glob("*.parquet")):
        return []
    glob = (directory / "*.parquet").as_posix()
    with duckdb.connect() as con:
        return con.execute(
            f"SELECT entity_id, as_of, values_json FROM read_parquet('{glob}')"
        ).fetchall()


def _row_set(rows: Sequence[tuple[Any, ...]]) -> frozenset[tuple[str, Any, str]]:
    """Content-only view of stored rows, for the idempotency check in `write_frame`.

    `values_json` is written with `sort_keys=True`, so two rows encoding the
    same feature values always compare equal here regardless of the
    dict-insertion order the transform that produced them happened to use.
    """
    return frozenset(
        (str(entity_id), as_of, str(values_json)) for entity_id, as_of, values_json in rows
    )


class DuckDbParquetFeatureStore:
    """`FeatureStore` for one `(feature_set, feature_set_version)`, over Parquet.

    Read-only from `get_features`'s perspective — writing is a separate
    method (`write_frame`) rather than part of the `FeatureStore` Protocol,
    matching `ports.py`'s own reasoning: a caller that only ever serves
    features should not depend on the ability to publish them.
    """

    def __init__(self, root: Path, feature_set: str, feature_set_version: str) -> None:
        self._dir = root / feature_set / feature_set_version
        self._feature_set = feature_set
        self._feature_set_version = feature_set_version

    def write_frame(self, frame: FeatureFrame) -> None:
        """Publish one immutable snapshot of this store's feature set.

        Idempotent per `as_of`, matching `publish_snapshot` and every write
        path elsewhere in this system: rebuilding at an `as_of` already
        published is a routine re-run (a scheduled job re-computing the
        current snapshot, say), not a new fact, and appending a duplicate
        Parquet file for it would double-count every entity in a later
        `get_features` read.

        Raises:
            ValueError: If `frame` belongs to a different
                `(feature_set, feature_set_version)` than this store was
                constructed for — writing it here would silently mix two
                definitions' rows in one directory.
            ImmutabilityError: If a snapshot already exists at `frame.as_of`
                with different rows. Two builds claiming the same `as_of`
                with different content means the input data or the
                transform changed between them — a real conflict, not a
                re-run, and one `write_frame` cannot silently resolve by
                picking either side.
        """
        if (frame.feature_set, frame.feature_set_version) != (
            self._feature_set,
            self._feature_set_version,
        ):
            raise ValueError(
                f"this store serves {self._feature_set!r} v{self._feature_set_version!r}, "
                f"not {frame.feature_set!r} v{frame.feature_set_version!r}"
            )
        if not frame.rows:
            return
        rows = [
            (str(row.entity_id), frame.as_of, json.dumps(dict(row.values), sort_keys=True))
            for row in frame.rows
        ]
        existing = [row for row in _read_parquet(self._dir) if row[1] == frame.as_of]
        if existing:
            if _row_set(existing) == _row_set(rows):
                return
            raise ImmutabilityError(
                f"a snapshot of {self._feature_set!r} v{self._feature_set_version!r} at "
                f"{frame.as_of} is already stored with different contents"
            )
        _write_parquet(self._dir, rows)

    def get_features(self, entity_ids: Sequence[CanonicalId], as_of: UtcDatetime) -> FeatureFrame:
        stored = _read_parquet(self._dir)
        eligible = [row for row in stored if row[1] <= as_of]
        if not eligible:
            return FeatureFrame(
                feature_set=self._feature_set,
                feature_set_version=self._feature_set_version,
                as_of=as_of,
            )

        newest_as_of = max(row[1] for row in eligible)
        wanted = set(entity_ids)
        rows = tuple(
            FeatureRow(
                entity_id=CanonicalId(str(entity_id)),
                values=json.loads(str(values_json)),
            )
            for entity_id, snapshot_as_of, values_json in eligible
            if snapshot_as_of == newest_as_of and CanonicalId(str(entity_id)) in wanted
        )
        return FeatureFrame(
            feature_set=self._feature_set,
            feature_set_version=self._feature_set_version,
            as_of=as_of,
            rows=rows,
        )

"""Storage ports, and the repository implementations that satisfy them.

Milestone 2 defines the ports only. The DuckDB/Parquet and PostgreSQL backends
(ADR-0005) land with the milestone that first has real data to persist, so
that ingestion and the feature store can be written against a stable contract
before any backend exists. See docs/ARCHITECTURE.md §5.5.
"""

from __future__ import annotations

from soccer_quant.data.storage.ports import (
    BronzeRepository,
    DatasetVersion,
    DatasetVersionRepository,
    QuarantineRepository,
    RecordRepository,
)

__all__ = [
    "BronzeRepository",
    "DatasetVersion",
    "DatasetVersionRepository",
    "QuarantineRepository",
    "RecordRepository",
]

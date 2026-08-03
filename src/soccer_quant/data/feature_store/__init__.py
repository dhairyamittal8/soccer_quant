"""Point-in-time-correct feature retrieval and the versioned feature
definition registry. See docs/ARCHITECTURE.md §5.6.
"""

from __future__ import annotations

from soccer_quant.data.feature_store.duckdb_parquet import DuckDbParquetFeatureStore
from soccer_quant.data.feature_store.ports import (
    FeatureFrame,
    FeatureRow,
    FeatureStore,
    FeatureValue,
    PointInTimeView,
)
from soccer_quant.data.feature_store.registry import (
    FeatureDefinition,
    FeatureDefinitionRepository,
    validate_frame_columns,
)
from soccer_quant.data.feature_store.snapshot import collect_lineage, publish_snapshot

__all__ = [
    "DuckDbParquetFeatureStore",
    "FeatureDefinition",
    "FeatureDefinitionRepository",
    "FeatureFrame",
    "FeatureRow",
    "FeatureStore",
    "FeatureValue",
    "PointInTimeView",
    "collect_lineage",
    "publish_snapshot",
    "validate_frame_columns",
]

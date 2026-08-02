"""The provider port, and the vendor adapters that implement it.

The port lives here rather than in `core/` because no domain-layer code ever
calls a provider — models, pricing, and risk read Gold and the feature store,
and only ingestion talks to providers at all (ADR-0008). It is the data
layer's own boundary, so it sits next to the adapters that satisfy it.

One subpackage per vendor. The first concrete adapter lands in Milestone 3,
once a provider has actually been evaluated; Milestone 2 defines only the
contract. See docs/ARCHITECTURE.md §5.2 and `DATA_LAYER_DESIGN.md` §3.
"""

from __future__ import annotations

from soccer_quant.data.providers.ports import (
    CachePolicy,
    ComplianceFlag,
    DataProvider,
    DatasetType,
    FetchParams,
    ProviderTier,
    RateLimitPolicy,
    RawBatch,
    UpdatePattern,
)

__all__ = [
    "CachePolicy",
    "ComplianceFlag",
    "DataProvider",
    "DatasetType",
    "FetchParams",
    "ProviderTier",
    "RateLimitPolicy",
    "RawBatch",
    "UpdatePattern",
]

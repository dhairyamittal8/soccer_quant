"""Shared, dependency-free domain primitives: value types, identifiers, and
the exception hierarchy.

Everything in this package must remain free of I/O and free of any vendor
or storage-engine dependency. It defines the vocabulary that every other
layer (data, models, pricing, risk) is written against, per
docs/ARCHITECTURE.md §3 — dependencies point inward, and this is the
innermost layer. In particular, nothing here may import `nautilus_trader`:
the engine integration boundary in §3.1 exists precisely so that this
vocabulary outlives any engine decision.
"""

from __future__ import annotations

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
from soccer_quant.core.identifiers import (
    CanonicalId,
    EntityType,
    NaturalKeyPart,
    derive_canonical_id,
    normalize_name,
)
from soccer_quant.core.types import (
    Confidence,
    DateRange,
    DecimalOdds,
    MatchStatus,
    Score,
)

__all__ = [
    "CanonicalId",
    "Confidence",
    "ConfigurationError",
    "DatasetVersionError",
    "DateRange",
    "DecimalOdds",
    "DomainError",
    "EntityType",
    "ImmutabilityError",
    "MatchStatus",
    "NaturalKeyPart",
    "ProviderError",
    "ProviderFetchError",
    "ProviderParseError",
    "ProviderUnavailableError",
    "RateLimitError",
    "RecordNotFoundError",
    "SchemaError",
    "Score",
    "SoccerQuantError",
    "StorageError",
    "derive_canonical_id",
    "normalize_name",
]

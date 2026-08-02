"""Canonical pydantic entity definitions — the contract every adapter maps into.

Every provider-specific field name, unit, and quirk is translated to canonical
form inside its adapter and nowhere else. Nothing vendor-shaped crosses this
boundary: no downstream query, feature, or model ever sees a provider's field
names. See docs/ARCHITECTURE.md §5.3, and `DATA_LAYER_DESIGN.md` §2 for the
field-level specification these implement.

The entity set is deliberately incomplete. Injury, suspension, referee, and
team-news entities arrive in M7 alongside the adapters that populate them,
because their canonical shape should be settled against a real provider
payload rather than guessed at now (docs/ARCHITECTURE.md §8.2).
"""

from __future__ import annotations

from soccer_quant.data.schemas.envelope import (
    CanonicalRecord,
    SourceRef,
    TemporalRecord,
)
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.observations import (
    MarketValue,
    MatchTeamStats,
    PlayerMatchStats,
    TeamRating,
    TransferEvent,
    TransferType,
    WeatherObservation,
)
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.data.schemas.reference import (
    Competition,
    CountryCode,
    Player,
    Season,
    Team,
    Venue,
)

__all__ = [
    "CanonicalRecord",
    "Competition",
    "CountryCode",
    "Fixture",
    "MarketValue",
    "MatchResult",
    "MatchTeamStats",
    "OddsQuote",
    "OddsSide",
    "Player",
    "PlayerMatchStats",
    "Season",
    "SourceRef",
    "Team",
    "TeamRating",
    "TemporalRecord",
    "TransferEvent",
    "TransferType",
    "Venue",
    "WeatherObservation",
]

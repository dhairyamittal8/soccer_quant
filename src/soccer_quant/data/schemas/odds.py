"""Odds quotes, modelled as a time series from the first record.

This is the one entity where free and paid providers differ most in *shape*,
so the schema absorbs that difference now rather than through a migration
later. football-data.co.uk publishes one closing snapshot per match and
bookmaker; Pinnacle, Betfair, and The Odds API publish many observations as a
line moves. Keying every quote on `observed_at` means a free-tier provider
simply produces a series of length one, a paid provider produces a long one,
and no downstream query changes shape when that switch happens
(`DATA_LAYER_DESIGN.md` §9).

Two fields exist here that a naive "just the price" model would omit, for the
same reason the market taxonomy defines all six markets up front (ADR-0003):
adding either later would mean re-keying every odds row already ingested.

- `side` distinguishes backing from laying. An exchange quotes both, and they
  are different prices for different positions. Betfair is the venue this
  platform's roadmap targets, so a schema that could only express a
  bookmaker's single price would need re-keying the moment exchange data
  arrived.
- `available_size` records how much was actually on offer. Realistic execution
  modelling depends on it (docs/ARCHITECTURE.md §8.6): a backtest that assumes
  unlimited liquidity at the quoted price overstates achievable edge, and the
  information cannot be recovered after the fact.

Deliberately *absent*: a "this is the closing line" flag. Closing price is
derived — the last observation before kickoff — rather than stored, because a
stored flag can disagree with the series it sits in, and when it does there is
no way to tell which is right. CLV is central enough to the platform's notion
of edge (§7) that its input should have exactly one definition.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import ClassVar

from pydantic import Field

from soccer_quant.core.identifiers import CanonicalId, EntityType, NaturalKeyPart
from soccer_quant.core.markets import Runner
from soccer_quant.core.types import DecimalOdds, UtcDatetime
from soccer_quant.data.schemas.envelope import TemporalRecord


class OddsSide(StrEnum):
    """Which side of a price a quote represents."""

    BACK = "back"
    """Betting that the selection wins. The only side a bookmaker offers."""

    LAY = "lay"
    """Betting that the selection loses — offered by exchanges.

    Not the inverse of a back price: an exchange quotes back and lay
    separately with a spread between them, and treating one as derivable from
    the other would silently invent liquidity that was never on offer.
    """


class OddsQuote(TemporalRecord):
    """One price, from one source, for one runner, observed at one instant."""

    entity_type: ClassVar[EntityType] = EntityType.ODDS_QUOTE

    fixture_id: CanonicalId
    bookmaker: str = Field(min_length=1)
    """The bookmaker or exchange quoting the price.

    A free-form string rather than an enum: the set of books is open, changes
    without notice, and a new one appearing must not require a code change to
    ingest. The cost is that spelling is not enforced here, which is why the
    provider adapter — not the caller — is responsible for emitting a
    consistent identifier.
    """

    runner: Runner
    """What is being priced: a market together with one of its selections."""

    side: OddsSide = OddsSide.BACK
    """Defaulted to BACK because every bookmaker quote is one, and exchange
    adapters are the only callers that must be explicit."""

    price: DecimalOdds
    available_size: Decimal | None = Field(default=None, ge=Decimal("0"))
    """Stake matchable at this price, in the account's currency.

    `None` for bookmakers, which do not publish it. Zero is meaningful and
    distinct from `None`: an exchange showing a price with no size is a real
    observation of an untradeable price, and collapsing it to "unknown" would
    let a backtest fill against it.
    """

    observed_at: UtcDatetime

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        # A quote is identified by what was priced, by whom, on which side,
        # and when. Price itself is excluded: two different prices for the
        # same runner from the same book at the same instant is a
        # contradiction, and giving them separate identities would store both
        # rather than surfacing the conflict.
        return (
            self.fixture_id,
            self.bookmaker,
            self.side.value,
            *self.runner.key_parts,
            self.observed_at,
        )

    @property
    def event_time(self) -> UtcDatetime:
        return self.observed_at

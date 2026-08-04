"""Observations attached to fixtures, teams, and players.

Match statistics, ratings, market values, transfers, and weather. What these
have in common is that each is a fact about the world at a point in time,
which is why they are all `TemporalRecord`.

Numeric fields are almost all optional. That is deliberate rather than lax:
free-tier providers publish wildly different subsets of the same statistics,
and a schema demanding every field would reject a usable record because one
column was missing. The boundary's job is to reject records that are *wrong*
— a negative shot count, a possession share above 100 — not records that are
merely incomplete. Distinguishing "this provider does not publish xG" from
"this match had zero xG" is exactly what `None` is for, and conflating them by
defaulting to zero would put fabricated zeros into model training data.

Range constraints here are hard impossibilities only. Softer bounds — xG above
6, an implausible Elo swing — belong to the data quality framework
(`DATA_LAYER_DESIGN.md` §6), which reports and flags rather than rejects,
because an unusual value is sometimes real and should be visible rather than
discarded.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import ClassVar

from pydantic import Field

from soccer_quant.core.identifiers import CanonicalId, EntityType, NaturalKeyPart
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.schemas.envelope import TemporalRecord


def _midnight_utc(value: date) -> datetime:
    """Interpret a date-valued fact as an instant, for ordering purposes.

    Some facts are dated rather than timestamped: an Elo rating is "as of
    Tuesday", not "as of 14:32:07". Ordering a time series still needs an
    instant, so the date is anchored at midnight UTC.

    This is a presentation choice with no bearing on point-in-time
    correctness, which always filters on `ingested_at` rather than on event
    time. A rating dated Tuesday but published Thursday is still invisible
    until Thursday.
    """
    return datetime.combine(value, datetime.min.time(), tzinfo=UTC)


class MatchTeamStats(TemporalRecord):
    """One team's aggregate statistics from one match."""

    entity_type: ClassVar[EntityType] = EntityType.MATCH_TEAM_STATS

    fixture_id: CanonicalId
    team_id: CanonicalId
    kickoff_utc: UtcDatetime
    is_home: bool
    """Whether this row is the home side.

    Derivable by joining to the fixture, but carried here so that the single
    most common grouping in football modelling — home versus away splits —
    does not require a join, and so a row is interpretable on its own.
    """

    expected_goals: float | None = Field(default=None, ge=0.0)
    expected_goals_against: float | None = Field(default=None, ge=0.0)
    shots: int | None = Field(default=None, ge=0)
    shots_on_target: int | None = Field(default=None, ge=0)
    possession_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    corners: int | None = Field(default=None, ge=0)
    fouls: int | None = Field(default=None, ge=0)
    yellow_cards: int | None = Field(default=None, ge=0)
    red_cards: int | None = Field(default=None, ge=0)

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.fixture_id, self.team_id)

    @property
    def event_time(self) -> UtcDatetime:
        return self.kickoff_utc


class PlayerMatchStats(TemporalRecord):
    """One player's statistics from one match."""

    entity_type: ClassVar[EntityType] = EntityType.PLAYER_MATCH_STATS

    fixture_id: CanonicalId
    player_id: CanonicalId
    team_id: CanonicalId
    kickoff_utc: UtcDatetime

    minutes_played: int | None = Field(default=None, ge=0, le=150)
    """Capped at 150 rather than 90: extra time adds 30, and stoppage time is
    counted by some providers, so anything up to ~130 is legitimate. Beyond
    150 is a parsing error, not a long match."""

    goals: int | None = Field(default=None, ge=0)
    assists: int | None = Field(default=None, ge=0)
    expected_goals: float | None = Field(default=None, ge=0.0)
    expected_assists: float | None = Field(default=None, ge=0.0)
    shots: int | None = Field(default=None, ge=0)

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.fixture_id, self.player_id)

    @property
    def event_time(self) -> UtcDatetime:
        return self.kickoff_utc


class TeamRating(TemporalRecord):
    """A team's strength rating from one rating system, on one date.

    A time series, never a current value. Storing only "the team's Elo" would
    make every historical backtest read today's rating for a match played
    three years ago — the single most common way a sports-betting backtest
    lies to its author.
    """

    entity_type: ClassVar[EntityType] = EntityType.TEAM_RATING

    team_id: CanonicalId
    rating_system: str = Field(min_length=1)
    """Which system produced this rating, e.g. "clubelo".

    Part of the natural key, so two systems' ratings for one team on one date
    coexist rather than overwriting each other. Without it, adding a second
    rating source would silently start clobbering the first.
    """

    as_of: date
    """Narrowed from the envelope's optional `as_of`: a rating without a
    validity date is unusable, since the entire point is that it changes."""

    rating: float

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.team_id, self.rating_system, self.as_of)

    @property
    def event_time(self) -> UtcDatetime:
        return _midnight_utc(self.as_of)


class MarketValue(TemporalRecord):
    """A player's estimated transfer value on a date."""

    entity_type: ClassVar[EntityType] = EntityType.MARKET_VALUE

    player_id: CanonicalId
    as_of: date
    value_eur: Decimal = Field(ge=Decimal("0"))
    """Valuation in euros. `Decimal` rather than `float` because these are
    monetary amounts, and because provider values are published as exact
    figures that should not acquire rounding error in transit."""

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.player_id, self.as_of)

    @property
    def event_time(self) -> UtcDatetime:
        return _midnight_utc(self.as_of)


class TransferType(StrEnum):
    """How a player moved between clubs."""

    PERMANENT = "permanent"
    LOAN = "loan"
    LOAN_RETURN = "loan_return"
    FREE = "free"
    RETIREMENT = "retirement"
    UNKNOWN = "unknown"
    """Explicit rather than `None`.

    Providers frequently report a move without classifying it, and an explicit
    UNKNOWN is honest where a guess would not be — a loan misread as a
    permanent transfer changes what a squad looked like on a given date.
    """


class TransferEvent(TemporalRecord):
    """A player's move between clubs."""

    entity_type: ClassVar[EntityType] = EntityType.TRANSFER_EVENT

    player_id: CanonicalId
    transfer_date: date
    from_team_id: CanonicalId | None = None
    to_team_id: CanonicalId | None = None
    """Either end may be absent: a player entering from a club outside our
    competition scope has no resolvable origin, and a retirement has no
    destination. Both being absent is meaningless but is left to the quality
    framework rather than rejected here, since it usually indicates an
    unresolved crosswalk entry that is worth seeing rather than dropping."""

    transfer_type: TransferType = TransferType.UNKNOWN
    fee_eur: Decimal | None = Field(default=None, ge=Decimal("0"))
    """`None` when undisclosed — which is common, and different from zero. A
    free transfer has a fee of zero; an undisclosed fee is unknown, and
    averaging the two together would be wrong in both directions."""

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.player_id, self.transfer_date, self.from_team_id, self.to_team_id)

    @property
    def event_time(self) -> UtcDatetime:
        return _midnight_utc(self.transfer_date)


class WeatherObservation(TemporalRecord):
    """Weather at a venue, at an instant near a fixture's kickoff."""

    entity_type: ClassVar[EntityType] = EntityType.WEATHER_OBSERVATION

    fixture_id: CanonicalId
    venue_id: CanonicalId
    observed_at: UtcDatetime
    """Kept distinct from kickoff. A forecast retrieved days ahead and an
    observation recorded at kickoff are different facts about different
    instants, and the series must be able to hold both — which is also what
    lets a model use only the forecast that existed at prediction time."""

    temperature_c: float | None = Field(default=None, ge=-60.0, le=60.0)
    wind_kph: float | None = Field(default=None, ge=0.0)
    precipitation_mm: float | None = Field(default=None, ge=0.0)
    humidity_pct: float | None = Field(default=None, ge=0.0, le=100.0)

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.fixture_id, self.observed_at)

    @property
    def event_time(self) -> UtcDatetime:
        return self.observed_at


class PlayerAvailabilityStatus(StrEnum):
    """A player's fitness/eligibility to play, as one provider reports it.

    Modelled as the union `data/providers/fpl.py`'s own payload actually
    uses (M7) rather than as two separate "injury" and "suspension" concepts
    guessed at ahead of a real payload — per ARCHITECTURE.md §5.3's own rule
    for this milestone's new entities, the canonical shape is settled
    against what a provider actually reports. A provider distinguishing
    injury from suspension in free text (`PlayerAvailability.reason`) can
    still be read that way; the status itself only needs to answer "is this
    player available," which is the question every consumer actually asks.
    """

    AVAILABLE = "available"
    DOUBTFUL = "doubtful"
    INJURED = "injured"
    SUSPENDED = "suspended"
    UNAVAILABLE = "unavailable"
    """Not injured or suspended, but not selectable either — departed the
    club, out on loan, or similar. Distinct from `AVAILABLE` because a squad
    continuity feature must not count this player as part of the pool."""


class PlayerAvailability(TemporalRecord):
    """One player's availability status, as of one point in time.

    A time series, like `TeamRating`: a player's status changes over a
    season (injured, then doubtful, then available again), and a squad
    continuity feature needs that history, not just today's snapshot.
    """

    entity_type: ClassVar[EntityType] = EntityType.PLAYER_AVAILABILITY

    player_id: CanonicalId
    team_id: CanonicalId
    status: PlayerAvailabilityStatus
    as_of: UtcDatetime
    """When this status became true in the world, per the provider's own
    timestamp — not when we polled it. Narrowed to required (unlike
    `envelope`'s optional `as_of`) for the same reason `TeamRating.as_of`
    is: a status with no validity instant is unusable, since the entire
    point is that it changes."""

    reason: str | None = Field(default=None)
    """Free text, e.g. "Groin injury - Expected back 21 Aug" or "Suspended
    until 29 Aug". Not parsed into a structured return-date field: providers
    phrase this inconsistently enough that a parsed date would be a guess
    dressed up as data, whereas the text itself is exactly what was
    reported."""

    chance_of_playing_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    """The provider's own estimate, where it publishes one (typically only
    for `DOUBTFUL`). `None` elsewhere, not defaulted to 0 or 100 — an
    `INJURED` player with no explicit percentage is not the same claim as
    one a provider has scored at exactly 0%."""

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.player_id, self.as_of)

    @property
    def event_time(self) -> UtcDatetime:
        return self.as_of


class RefereeMatchStats(TemporalRecord):
    """One match's officiating record: who refereed it, and the cards and
    fouls counted for each side.

    One row per match, not per team (unlike `MatchTeamStats`) -- a referee
    is a fact about the fixture as a whole, not about either side, so
    `fixture_id` alone is the natural key.
    """

    entity_type: ClassVar[EntityType] = EntityType.REFEREE_MATCH_STATS

    fixture_id: CanonicalId
    referee_id: CanonicalId
    referee_name: str = Field(min_length=1)
    """Kept alongside `referee_id` for the same reason `SourceRef.provider_
    native_name` exists elsewhere: `referee_id` is a hash, unreadable in a
    log or a query result without a join back to this field."""

    kickoff_utc: UtcDatetime

    home_yellow_cards: int | None = Field(default=None, ge=0)
    away_yellow_cards: int | None = Field(default=None, ge=0)
    home_red_cards: int | None = Field(default=None, ge=0)
    away_red_cards: int | None = Field(default=None, ge=0)
    home_fouls: int | None = Field(default=None, ge=0)
    away_fouls: int | None = Field(default=None, ge=0)
    """Penalties awarded are not modelled: football-data.co.uk's Premier
    League CSV (verified live) has no penalty column, so a field here would
    be permanently `None` for every real row rather than a genuine gap
    between providers -- undocumented absence would be indistinguishable
    from "this match had no penalties," which is not a claim this schema
    can honestly make."""

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.fixture_id,)

    @property
    def event_time(self) -> UtcDatetime:
        return self.kickoff_utc

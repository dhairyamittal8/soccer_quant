"""Shared value types used across the data, model, pricing, and risk layers.

These exist so that a constraint is stated once, at the type, rather than
re-checked at every call site that happens to remember. A `Confidence` that
cannot be 1.4 and a `DecimalOdds` that cannot be 0.8 remove a whole class of
"validate the inputs again just in case" defensive code from downstream
layers, and — more importantly — remove the case where one of those layers
forgets.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


def _require_utc(value: datetime) -> datetime:
    """Reject naive datetimes and normalize aware ones to UTC.

    A naive datetime is rejected rather than assumed to be UTC. Assuming would
    be convenient and is the standard way this bug enters a system: a provider
    reports a kickoff in local time, nobody notices, and every point-in-time
    cutoff for that fixture is off by an hour or more. In a system whose
    central correctness property is "a feature may only use records ingested
    before time T" (docs/ARCHITECTURE.md §5.4), a silent timezone assumption is
    a silent lookahead bug — and lookahead bugs inflate backtest performance
    without ever failing a test.

    Aware datetimes in other zones are converted rather than rejected, because
    a provider stating an explicit offset has given us unambiguous information;
    there is nothing to guess.
    """
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError(
            "naive datetime rejected: supply an explicit timezone. "
            "An assumed timezone is a silent point-in-time error."
        )
    return value.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_require_utc)]
"""A timezone-aware instant, normalized to UTC.

Every datetime crossing into a canonical record uses this. Storing a mix of
naive and aware values is how comparisons between them start raising
`TypeError` in one code path and silently comparing wrong in another.
"""

Confidence = Annotated[float, Field(ge=0.0, le=1.0)]
"""How much the system trusts a record or a resolution, in [0, 1].

Attached to crosswalk resolutions and to canonical records assembled from
multiple providers. Deliberately not a bare bool: entity resolution is
genuinely uncertain (two players share a name; a fuzzy name match scores
0.91), and collapsing that to "resolved / not resolved" throws away the
information a consumer needs to decide whether to use the record. Unresolved
entities reach Gold with a lowered confidence rather than being dropped, so
that a stalled review queue degrades data quality visibly instead of
silently starving models of rows.
"""

DecimalOdds = Annotated[Decimal, Field(gt=Decimal("1"))]
"""Odds in decimal (European) format: total return per unit staked.

`Decimal`, not `float`. Odds arrive as decimal text from every provider,
and prices like 1.91 have no exact binary representation — round-tripping
them through `float` introduces differences that show up as spurious
odds-movement events in a time series keyed on price, and as
one-cent-off discrepancies when settlement is eventually computed. Parsing
provider text straight into `Decimal` keeps the value exactly as quoted.

Strictly greater than 1: decimal odds include the returned stake, so 1.0
would mean "risk your stake to win nothing" and anything below it would mean
a guaranteed loss. Neither is a real quote, and both are usually a parsing
bug — a fractional or American price read as decimal.
"""


class MatchStatus(StrEnum):
    """Lifecycle state of a fixture.

    Modelled explicitly rather than inferred from whether a result exists,
    because the distinction between "no result yet" and "no result ever"
    matters to everything downstream. A postponed match must not be treated
    as a 0-0 draw, must not count toward a team's recent form, and must not
    silently disappear from a fixture list — Champions League and domestic
    postponements are common enough that guessing here would corrupt
    features systematically rather than randomly.
    """

    SCHEDULED = "scheduled"
    IN_PLAY = "in_play"
    FINISHED = "finished"
    POSTPONED = "postponed"
    CANCELLED = "cancelled"
    ABANDONED = "abandoned"
    """Started but not completed. Distinct from CANCELLED: a partial result
    exists and competition rules vary on whether it stands, so the decision
    belongs to whoever consumes it, not to the ingestion layer."""

    @property
    def is_terminal(self) -> bool:
        """Whether this fixture will produce no further state changes."""
        return self in _TERMINAL_STATUSES

    @property
    def has_countable_result(self) -> bool:
        """Whether a result from this fixture should count as a played match.

        Only `FINISHED` qualifies. Abandoned matches are excluded despite
        often carrying a scoreline, because whether that scoreline stands is
        a competition-rules question this layer has no business deciding.
        """
        return self is MatchStatus.FINISHED


_TERMINAL_STATUSES = frozenset(
    {
        MatchStatus.FINISHED,
        MatchStatus.CANCELLED,
        MatchStatus.ABANDONED,
    }
)


class Score(BaseModel):
    """A goals-for/goals-against pair from the home team's perspective.

    Used both as a match result and as the selection on a Correct Score
    market, which is why it lives in `core` rather than in either the schema
    or the market module.

    Frozen so it can be used as a dict key and safely shared — a score that
    can be mutated after being recorded is a score that can disagree with the
    record it came from.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    home: int = Field(ge=0)
    away: int = Field(ge=0)

    @property
    def total_goals(self) -> int:
        """Combined goals. The quantity Over/Under markets settle against."""
        return self.home + self.away

    @property
    def goal_margin(self) -> int:
        """Home goals minus away goals; negative when the away team led.

        The quantity Asian Handicap markets settle against, before the
        handicap is applied.
        """
        return self.home - self.away

    @property
    def both_teams_scored(self) -> bool:
        """Whether both sides scored. The quantity BTTS markets settle against."""
        return self.home > 0 and self.away > 0

    def __str__(self) -> str:
        return f"{self.home}-{self.away}"


class DateRange(BaseModel):
    """A closed date interval, used for seasons and for provider fetch windows.

    Closed at both ends — both `start` and `end` are included — because that
    is how competition seasons and provider query parameters are both
    expressed. A half-open convention would mean translating at every
    boundary, which is precisely where off-by-one errors live.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    start: date
    end: date

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        """Reject an inverted range at construction rather than at use.

        An inverted range does not raise anywhere obvious — it quietly
        matches nothing, so a fetch returns zero rows and a season looks
        empty. Failing here makes the cause visible at the point the mistake
        was made.
        """
        if self.end < self.start:
            raise ValueError(f"date range ends before it starts: {self.start} to {self.end}")
        return self

    def contains(self, value: date) -> bool:
        """Whether `value` falls within this range, inclusive of both ends."""
        return self.start <= value <= self.end

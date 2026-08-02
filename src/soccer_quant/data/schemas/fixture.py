"""Fixtures and their results — the spine everything else attaches to.

A fixture is the central join key of the whole data layer: odds, statistics,
and weather all reference one. Its identity therefore matters more than any
other entity's, and the trade-off it embodies is documented on `Fixture` below
rather than buried.

Result is a separate record from fixture rather than optional fields on it.
That separation is what preserves "what did we know, and when": a fixture is
known weeks in advance, its result arrives afterwards, and they have genuinely
different `ingested_at` values. Folding the result into the fixture would
force one ingestion timestamp to stand for two facts learned at different
times, which is precisely the bitemporal collapse that produces lookahead.
"""

from __future__ import annotations

from typing import ClassVar, Self

from pydantic import model_validator

from soccer_quant.core.identifiers import CanonicalId, EntityType, NaturalKeyPart
from soccer_quant.core.types import MatchStatus, Score, UtcDatetime
from soccer_quant.data.schemas.envelope import TemporalRecord


class Fixture(TemporalRecord):
    """A scheduled or played match between two teams."""

    entity_type: ClassVar[EntityType] = EntityType.FIXTURE

    competition_id: CanonicalId
    season_id: CanonicalId
    home_team_id: CanonicalId
    away_team_id: CanonicalId
    venue_id: CanonicalId | None = None
    """Where the match is played.

    Optional because free-tier providers often omit it, and a fixture without
    a venue is still fully usable for results and odds. Weather is the one
    consumer that hard-depends on it, which is why weather ingestion runs
    after venue resolution rather than resolving venues itself.
    """

    kickoff_utc: UtcDatetime
    status: MatchStatus = MatchStatus.SCHEDULED

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        # Keyed on the kickoff *date*, not the exact time. Providers disagree
        # about kickoff times by minutes, and times are corrected as matchdays
        # approach; keying on the timestamp would mint a new fixture every
        # time a provider adjusted one by five minutes, which is the more
        # common failure by a wide margin.
        #
        # The cost, accepted knowingly: a match postponed to a different date
        # derives a different identifier, so the postponed fixture does not
        # carry the original's identity forward. That is handled where it
        # belongs rather than by weakening the key — the original record
        # remains, marked POSTPONED, and the crosswalk maps the provider's own
        # fixture ID across the two, so the relationship is recorded rather
        # than inferred.
        #
        # Team IDs rather than names, so this key is stable against every
        # spelling difference the crosswalk has already resolved.
        return (
            self.competition_id,
            self.season_id,
            self.home_team_id,
            self.away_team_id,
            self.kickoff_utc.date(),
        )

    @property
    def event_time(self) -> UtcDatetime:
        return self.kickoff_utc

    @model_validator(mode="after")
    def _check_teams_differ(self) -> Self:
        """Reject a team playing itself.

        Always a crosswalk failure: two different provider names resolved to
        the same canonical team. Caught here because a self-fixture would
        otherwise flow into features as a real match, and a team's own form
        would silently include a match against itself.
        """
        if self.home_team_id == self.away_team_id:
            raise ValueError(
                f"home and away team are the same ({self.home_team_id}); "
                "this is an entity-resolution failure, not a real fixture"
            )
        return self


class MatchResult(TemporalRecord):
    """The final score of a played fixture."""

    entity_type: ClassVar[EntityType] = EntityType.MATCH_RESULT

    fixture_id: CanonicalId
    kickoff_utc: UtcDatetime
    """Denormalized from the fixture.

    Duplicated deliberately, for two reasons: it makes the result its own
    event time without a join, and it is the natural partition column for the
    results table. Fixture and result agreeing on it is a Gold-level
    consistency check, not something enforced here — this layer validates one
    record at a time and has no view of the other.
    """

    full_time: Score
    half_time: Score | None = None
    status: MatchStatus

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        # One result per fixture. A correction to a score is a new
        # `record_version` of the same record, not a second record — which is
        # what makes "what score did we believe on date X" answerable.
        return (self.fixture_id,)

    @property
    def event_time(self) -> UtcDatetime:
        return self.kickoff_utc

    @model_validator(mode="after")
    def _check_result_is_plausible(self) -> Self:
        """Reject results that contradict themselves or their own status.

        Two impossibilities, both of which are ingestion bugs rather than
        unusual matches:

        A result attached to a non-terminal fixture. A scheduled match has no
        final score, and a live one has no *final* score yet. Accepting one
        would let a placeholder 0-0 enter the results table and be counted as
        a played draw by every form feature downstream.

        A half-time score exceeding full time. Goals do not un-score, so this
        means the two scorelines came from different matches, or home and away
        were swapped in one of them — either way, silently keeping it would
        corrupt any feature built on either.
        """
        if not self.status.is_terminal:
            raise ValueError(
                f"a result cannot exist for a {self.status.value} fixture: "
                "only a terminal fixture has a final score"
            )
        if self.half_time is not None and (
            self.half_time.home > self.full_time.home or self.half_time.away > self.full_time.away
        ):
            raise ValueError(
                f"half-time score {self.half_time} exceeds full-time {self.full_time}: "
                "goals cannot be un-scored, so these are not the same match"
            )
        return self

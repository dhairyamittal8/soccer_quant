"""Tests for soccer_quant.data.schemas.fixture.

The fixture is the spine everything else joins to, so its identity behaviour is
tested more heavily than any other entity's — in particular the deliberate
choice to key on kickoff *date* rather than timestamp, which trades one failure
mode for a rarer one and should not be changed without noticing.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult

COMPETITION = derive_canonical_id(EntityType.COMPETITION, "Premier League", "ENG")
SEASON = derive_canonical_id(EntityType.SEASON, COMPETITION, "2025-2026")
ARSENAL = derive_canonical_id(EntityType.TEAM, "Arsenal", "ENG")
CHELSEA = derive_canonical_id(EntityType.TEAM, "Chelsea", "ENG")
KICKOFF = datetime(2025, 8, 16, 14, 0, tzinfo=UTC)


def make_fixture(
    source: SourceRef,
    ingested_at: datetime,
    *,
    home: CanonicalId = ARSENAL,
    away: CanonicalId = CHELSEA,
    kickoff: datetime = KICKOFF,
    status: MatchStatus = MatchStatus.SCHEDULED,
) -> Fixture:
    return Fixture(
        competition_id=COMPETITION,
        season_id=SEASON,
        home_team_id=home,
        away_team_id=away,
        kickoff_utc=kickoff,
        status=status,
        ingested_at=ingested_at,
        sources=(source,),
    )


class TestFixtureIdentity:
    def test_a_kickoff_time_correction_preserves_identity(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The common case by a wide margin: providers disagree about kickoff
        # times by minutes, and times are corrected as matchdays approach.
        # Keying on the timestamp would mint a new fixture each time.
        original = make_fixture(source, ingested_at)
        corrected = make_fixture(source, ingested_at, kickoff=KICKOFF + timedelta(minutes=15))

        assert original.canonical_id == corrected.canonical_id

    def test_a_postponement_to_another_date_changes_identity(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The accepted cost of keying on the date. Documented on the model:
        # the original record remains, marked POSTPONED, and the crosswalk
        # relates the two via the provider's own fixture ID — the relationship
        # is recorded rather than inferred from a weaker key.
        original = make_fixture(source, ingested_at)
        postponed = make_fixture(source, ingested_at, kickoff=KICKOFF + timedelta(days=14))

        assert original.canonical_id != postponed.canonical_id

    def test_the_reverse_fixture_is_a_different_match(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        home_leg = make_fixture(source, ingested_at)
        away_leg = make_fixture(source, ingested_at, home=CHELSEA, away=ARSENAL)

        assert home_leg.canonical_id != away_leg.canonical_id

    def test_the_same_pairing_in_another_season_is_a_different_match(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        this_season = make_fixture(source, ingested_at)
        next_season = Fixture(
            competition_id=COMPETITION,
            season_id=derive_canonical_id(EntityType.SEASON, COMPETITION, "2026-2027"),
            home_team_id=ARSENAL,
            away_team_id=CHELSEA,
            kickoff_utc=KICKOFF,
            ingested_at=ingested_at,
            sources=(source,),
        )

        assert this_season.canonical_id != next_season.canonical_id


class TestFixtureValidation:
    def test_a_team_cannot_play_itself(self, source: SourceRef, ingested_at: datetime) -> None:
        # Always a crosswalk failure: two provider names resolved to one
        # canonical team. Left unchecked, a team's form would include a match
        # against itself.
        with pytest.raises(ValidationError, match="entity-resolution failure"):
            make_fixture(source, ingested_at, away=ARSENAL)

    def test_venue_is_optional(self, source: SourceRef, ingested_at: datetime) -> None:
        assert make_fixture(source, ingested_at).venue_id is None

    def test_status_defaults_to_scheduled(self, source: SourceRef, ingested_at: datetime) -> None:
        assert make_fixture(source, ingested_at).status is MatchStatus.SCHEDULED

    def test_event_time_is_kickoff(self, source: SourceRef, ingested_at: datetime) -> None:
        assert make_fixture(source, ingested_at).event_time == KICKOFF


class TestMatchResult:
    def _result(
        self,
        source: SourceRef,
        ingested_at: datetime,
        *,
        full_time: Score,
        half_time: Score | None = None,
        status: MatchStatus = MatchStatus.FINISHED,
    ) -> MatchResult:
        return MatchResult(
            fixture_id=derive_canonical_id(EntityType.FIXTURE, "arsenal-chelsea"),
            kickoff_utc=KICKOFF,
            full_time=full_time,
            half_time=half_time,
            status=status,
            ingested_at=ingested_at,
            sources=(source,),
        )

    def test_a_result_is_keyed_only_by_its_fixture(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # A corrected score is a new record_version of one record, not a
        # second record — which is what makes "what score did we believe on
        # date X" answerable.
        first = self._result(source, ingested_at, full_time=Score(home=2, away=1))
        corrected = self._result(source, ingested_at, full_time=Score(home=3, away=1))

        assert first.canonical_id == corrected.canonical_id

    def test_a_result_cannot_exist_for_a_scheduled_fixture(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Otherwise a placeholder 0-0 enters the results table and is counted
        # as a played draw by every form feature downstream.
        with pytest.raises(ValidationError, match="only a terminal fixture"):
            self._result(
                source,
                ingested_at,
                full_time=Score(home=0, away=0),
                status=MatchStatus.SCHEDULED,
            )

    def test_a_result_cannot_exist_for_a_live_fixture(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        with pytest.raises(ValidationError, match="only a terminal fixture"):
            self._result(
                source,
                ingested_at,
                full_time=Score(home=1, away=0),
                status=MatchStatus.IN_PLAY,
            )

    def test_an_abandoned_match_may_carry_a_partial_score(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Whether an abandoned scoreline stands is a competition-rules
        # question this layer does not decide — but the record must exist for
        # someone else to decide about.
        result = self._result(
            source,
            ingested_at,
            full_time=Score(home=1, away=0),
            status=MatchStatus.ABANDONED,
        )

        assert result.status.has_countable_result is False

    def test_half_time_cannot_exceed_full_time(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Goals do not un-score, so this means the two scorelines came from
        # different matches, or home and away were swapped in one of them.
        with pytest.raises(ValidationError, match="cannot be un-scored"):
            self._result(
                source,
                ingested_at,
                full_time=Score(home=1, away=1),
                half_time=Score(home=2, away=0),
            )

    def test_an_equal_half_time_score_is_valid(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # A goalless second half is ordinary.
        result = self._result(
            source,
            ingested_at,
            full_time=Score(home=1, away=1),
            half_time=Score(home=1, away=1),
        )

        assert result.half_time == result.full_time

    def test_half_time_is_optional(self, source: SourceRef, ingested_at: datetime) -> None:
        assert self._result(source, ingested_at, full_time=Score(home=2, away=1)).half_time is None

    def test_event_time_is_kickoff(self, source: SourceRef, ingested_at: datetime) -> None:
        result = self._result(source, ingested_at, full_time=Score(home=2, away=1))

        assert result.event_time == KICKOFF

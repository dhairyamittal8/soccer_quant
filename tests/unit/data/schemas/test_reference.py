"""Tests for soccer_quant.data.schemas.reference.

Reference entities are what everything else joins against, so their identity
is the load-bearing property: an unstable natural key orphans history, and an
over-broad one merges two real entities into one. The tests here pin the
natural keys deliberately, because changing one is a data migration rather
than a refactor and should not pass review unnoticed.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from pydantic import ValidationError

from soccer_quant.core.types import DateRange
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.reference import (
    Competition,
    Player,
    Season,
    Team,
    Venue,
)


@pytest.fixture
def premier_league(source: SourceRef, ingested_at: datetime) -> Competition:
    return Competition(
        name="Premier League",
        country="ENG",
        tier=1,
        ingested_at=ingested_at,
        sources=(source,),
    )


class TestCompetition:
    def test_identity_is_name_plus_country(
        self, premier_league: Competition, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Country is in the key because competition names repeat globally —
        # "Premier League" alone is not distinctive.
        russian = Competition(
            name="Premier League",
            country="RUS",
            tier=1,
            ingested_at=ingested_at,
            sources=(source,),
        )

        assert premier_league.canonical_id != russian.canonical_id

    def test_tier_is_optional_rather_than_defaulted(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Defaulting a cup to tier 1 would make it indistinguishable from a
        # top division in any query filtering on tier.
        fa_cup = Competition(
            name="FA Cup", country="ENG", ingested_at=ingested_at, sources=(source,)
        )

        assert fa_cup.tier is None

    def test_continental_competitions_use_a_confederation_code(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        ucl = Competition(
            name="Champions League",
            country="UEF",
            ingested_at=ingested_at,
            sources=(source,),
        )

        assert ucl.canonical_id.startswith("competition-")

    def test_tier_must_be_positive(self, source: SourceRef, ingested_at: datetime) -> None:
        with pytest.raises(ValidationError):
            Competition(
                name="Premier League",
                country="ENG",
                tier=0,
                ingested_at=ingested_at,
                sources=(source,),
            )


class TestSeason:
    @pytest.mark.parametrize("label", ["2024-2025", "2024"])
    def test_accepts_split_year_and_single_year_labels(
        self,
        label: str,
        premier_league: Competition,
        source: SourceRef,
        ingested_at: datetime,
    ) -> None:
        # Single-year labels are real: the Nordic and North American calendars
        # run within one year.
        season = Season(
            competition_id=premier_league.canonical_id,
            label=label,
            date_range=DateRange(start=date(2024, 8, 1), end=date(2025, 5, 31)),
            ingested_at=ingested_at,
            sources=(source,),
        )

        assert season.label == label

    @pytest.mark.parametrize("label", ["24/25", "2024-25", "2024/2025", "season-1"])
    def test_rejects_ambiguous_label_formats(
        self,
        label: str,
        premier_league: Competition,
        source: SourceRef,
        ingested_at: datetime,
    ) -> None:
        # The label reaches the canonical ID. One provider writing "24/25"
        # where another writes "2024-2025" would mint two seasons for one
        # competition year, splitting its matches across two entities and
        # corrupting every per-season aggregate downstream.
        with pytest.raises(ValidationError):
            Season(
                competition_id=premier_league.canonical_id,
                label=label,
                date_range=DateRange(start=date(2024, 8, 1), end=date(2025, 5, 31)),
                ingested_at=ingested_at,
                sources=(source,),
            )

    def test_identity_is_competition_plus_label(
        self, premier_league: Competition, source: SourceRef, ingested_at: datetime
    ) -> None:
        span = DateRange(start=date(2024, 8, 1), end=date(2025, 5, 31))
        first = Season(
            competition_id=premier_league.canonical_id,
            label="2024-2025",
            date_range=span,
            ingested_at=ingested_at,
            sources=(source,),
        )
        second = Season(
            competition_id=premier_league.canonical_id,
            label="2025-2026",
            date_range=span,
            ingested_at=ingested_at,
            sources=(source,),
        )

        assert first.canonical_id != second.canonical_id


class TestTeam:
    def test_spelling_variants_resolve_to_one_identity(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        def team(name: str) -> Team:
            return Team(name=name, country="ESP", ingested_at=ingested_at, sources=(source,))

        assert team("Atlético Madrid").canonical_id == team("ATLETICO MADRID").canonical_id

    def test_same_name_in_different_countries_stays_distinct(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Genuinely distinct clubs share names across leagues, and there are
        # many of them.
        english = Team(name="Valencia", country="ENG", ingested_at=ingested_at, sources=(source,))
        spanish = Team(name="Valencia", country="ESP", ingested_at=ingested_at, sources=(source,))

        assert english.canonical_id != spanish.canonical_id

    def test_aliases_do_not_affect_identity(self, source: SourceRef, ingested_at: datetime) -> None:
        # This is the important one. Aliases exist to resolve a provider's
        # spelling onto a team; if they contributed to the identifier, then
        # *learning a new alias* would change the team's ID and orphan its
        # history — the resolution mechanism would break the identity it
        # exists to protect.
        without = Team(name="Arsenal", country="ENG", ingested_at=ingested_at, sources=(source,))
        with_aliases = Team(
            name="Arsenal",
            country="ENG",
            aliases=("Arsenal FC", "The Gunners"),
            ingested_at=ingested_at,
            sources=(source,),
        )

        assert without.canonical_id == with_aliases.canonical_id


class TestPlayer:
    def test_birthdate_separates_same_named_players(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        def player(birthdate: date) -> Player:
            return Player(
                name="Danny Ward",
                birthdate=birthdate,
                nationality="WAL",
                ingested_at=ingested_at,
                sources=(source,),
            )

        assert player(date(1993, 6, 22)).canonical_id != player(date(1991, 12, 11)).canonical_id

    def test_nationality_separates_same_named_players(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        def player(nationality: str) -> Player:
            return Player(
                name="Bruno",
                nationality=nationality,
                ingested_at=ingested_at,
                sources=(source,),
            )

        assert player("BRA").canonical_id != player("PRT").canonical_id

    def test_a_player_without_a_birthdate_is_still_ingestable(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Free-tier providers frequently omit it, and a record without one is
        # still worth having — but its identity is correspondingly weaker,
        # which is why such records warrant a lower resolution confidence.
        player = Player(name="Bruno", ingested_at=ingested_at, sources=(source,))

        assert player.canonical_id.startswith("player-")

    def test_missing_and_present_disambiguators_are_distinct_identities(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        anonymous = Player(name="Bruno", ingested_at=ingested_at, sources=(source,))
        identified = Player(
            name="Bruno",
            birthdate=date(1994, 9, 8),
            ingested_at=ingested_at,
            sources=(source,),
        )

        assert anonymous.canonical_id != identified.canonical_id


class TestVenue:
    def test_city_separates_generically_named_grounds(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # "Estadio Municipal" is not distinctive on its own.
        def venue(city: str) -> Venue:
            return Venue(
                name="Estadio Municipal",
                city=city,
                ingested_at=ingested_at,
                sources=(source,),
            )

        assert venue("Braga").canonical_id != venue("Butarque").canonical_id

    def test_coordinates_are_range_checked(self, source: SourceRef, ingested_at: datetime) -> None:
        # A swapped latitude/longitude pair is the classic version of this
        # bug, and it silently fetches weather for the wrong hemisphere.
        with pytest.raises(ValidationError):
            Venue(
                name="Anfield",
                latitude=120.0,
                longitude=-2.96,
                ingested_at=ingested_at,
                sources=(source,),
            )

    def test_coordinates_are_optional(self, source: SourceRef, ingested_at: datetime) -> None:
        venue = Venue(name="Anfield", city="Liverpool", ingested_at=ingested_at, sources=(source,))

        assert venue.latitude is None

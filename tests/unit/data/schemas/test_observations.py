"""Tests for soccer_quant.data.schemas.observations.

The recurring theme: optional means "not published", never "zero". Free-tier
providers publish wildly different subsets of the same statistics, and
defaulting an absent field to zero would put fabricated values into model
training data — a corruption that no downstream check can detect, because a
fabricated zero is indistinguishable from a real one.

The second theme is that ratings and valuations are time series, never current
values. Storing only "the team's Elo" is the single most common way a
sports-betting backtest lies to its author: every historical match silently
reads today's rating.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.observations import (
    MarketValue,
    MatchTeamStats,
    PlayerAvailability,
    PlayerAvailabilityStatus,
    PlayerMatchStats,
    RefereeMatchStats,
    TeamRating,
    TransferEvent,
    TransferType,
    WeatherObservation,
)

FIXTURE = derive_canonical_id(EntityType.FIXTURE, "arsenal-chelsea-2025-08-16")
ARSENAL = derive_canonical_id(EntityType.TEAM, "Arsenal", "ENG")
CHELSEA = derive_canonical_id(EntityType.TEAM, "Chelsea", "ENG")
PLAYER = derive_canonical_id(EntityType.PLAYER, "Bukayo Saka", date(2001, 9, 5), "ENG")
VENUE = derive_canonical_id(EntityType.VENUE, "Emirates Stadium", "London")
REFEREE = derive_canonical_id(EntityType.REFEREE, "Michael Oliver")
KICKOFF = datetime(2025, 8, 16, 14, 0, tzinfo=UTC)


class TestMatchTeamStats:
    def _stats(self, source: SourceRef, ingested_at: datetime, **kwargs: object) -> MatchTeamStats:
        defaults: dict[str, object] = {
            "fixture_id": FIXTURE,
            "team_id": ARSENAL,
            "kickoff_utc": KICKOFF,
            "is_home": True,
            "ingested_at": ingested_at,
            "sources": (source,),
        }
        return MatchTeamStats(**{**defaults, **kwargs})  # type: ignore[arg-type]

    def test_both_teams_rows_coexist_for_one_fixture(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        home = self._stats(source, ingested_at, team_id=ARSENAL, is_home=True)
        away = self._stats(source, ingested_at, team_id=CHELSEA, is_home=False)

        assert home.canonical_id != away.canonical_id

    def test_unpublished_statistics_stay_none(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # "This provider does not publish xG" and "this match had zero xG" are
        # different facts. Defaulting to zero would conflate them and feed
        # fabricated zeros into training data.
        stats = self._stats(source, ingested_at)

        assert stats.expected_goals is None
        assert stats.shots is None

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("expected_goals", -0.5),
            ("shots", -1),
            ("possession_pct", 101.0),
            ("possession_pct", -1.0),
            ("red_cards", -1),
        ],
    )
    def test_impossible_values_are_rejected(
        self, field: str, value: float, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Hard impossibilities only. Merely *implausible* values — xG of 7, a
        # huge Elo swing — belong to the quality framework, which flags rather
        # than rejects, because an unusual value is sometimes real.
        with pytest.raises(ValidationError):
            self._stats(source, ingested_at, **{field: value})

    def test_a_high_but_possible_xg_is_accepted(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        assert self._stats(source, ingested_at, expected_goals=7.4).expected_goals == 7.4

    def test_event_time_is_kickoff(self, source: SourceRef, ingested_at: datetime) -> None:
        assert self._stats(source, ingested_at).event_time == KICKOFF


class TestPlayerMatchStats:
    def _stats(
        self, source: SourceRef, ingested_at: datetime, **kwargs: object
    ) -> PlayerMatchStats:
        defaults: dict[str, object] = {
            "fixture_id": FIXTURE,
            "player_id": PLAYER,
            "team_id": ARSENAL,
            "kickoff_utc": KICKOFF,
            "ingested_at": ingested_at,
            "sources": (source,),
        }
        return PlayerMatchStats(**{**defaults, **kwargs})  # type: ignore[arg-type]

    def test_extra_time_and_stoppage_minutes_are_accepted(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # 90 is not the cap: extra time adds 30, and some providers count
        # stoppage time on top.
        assert self._stats(source, ingested_at, minutes_played=127).minutes_played == 127

    def test_an_impossible_minute_count_is_rejected(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        with pytest.raises(ValidationError):
            self._stats(source, ingested_at, minutes_played=200)

    def test_identity_is_fixture_plus_player(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Team is excluded from the key: a player's club can be recorded
        # inconsistently around a transfer, and including it would split one
        # appearance into two records.
        one = self._stats(source, ingested_at, team_id=ARSENAL)
        other = self._stats(source, ingested_at, team_id=CHELSEA)

        assert one.canonical_id == other.canonical_id

    def test_event_time_is_kickoff(self, source: SourceRef, ingested_at: datetime) -> None:
        assert self._stats(source, ingested_at).event_time == KICKOFF


class TestTeamRating:
    def _rating(
        self, source: SourceRef, ingested_at: datetime, *, as_of: date, system: str = "clubelo"
    ) -> TeamRating:
        return TeamRating(
            team_id=ARSENAL,
            rating_system=system,
            as_of=as_of,
            rating=1875.0,
            ingested_at=ingested_at,
            sources=(source,),
        )

    def test_ratings_on_different_dates_are_different_records(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The point of storing a series: a backtest of a 2023 match must read
        # the 2023 rating, not today's.
        first = self._rating(source, ingested_at, as_of=date(2025, 8, 1))
        second = self._rating(source, ingested_at, as_of=date(2025, 8, 8))

        assert first.canonical_id != second.canonical_id

    def test_two_rating_systems_coexist_for_one_team_and_date(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Without the system in the key, adding a second rating source would
        # silently start clobbering the first.
        clubelo = self._rating(source, ingested_at, as_of=date(2025, 8, 1), system="clubelo")
        internal = self._rating(source, ingested_at, as_of=date(2025, 8, 1), system="internal_elo")

        assert clubelo.canonical_id != internal.canonical_id

    def test_as_of_is_required(self, source: SourceRef, ingested_at: datetime) -> None:
        # Narrowed from the envelope's optional as_of: a rating without a
        # validity date is unusable, since the entire point is that it changes.
        with pytest.raises(ValidationError):
            TeamRating(  # type: ignore[call-arg]
                team_id=ARSENAL,
                rating_system="clubelo",
                rating=1875.0,
                ingested_at=ingested_at,
                sources=(source,),
            )

    def test_event_time_anchors_a_dated_fact_to_midnight_utc(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        rating = self._rating(source, ingested_at, as_of=date(2025, 8, 1))

        assert rating.event_time == datetime(2025, 8, 1, tzinfo=UTC)


class TestMarketValue:
    def test_valuations_are_a_series_per_player(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        def valuation(as_of: date) -> MarketValue:
            return MarketValue(
                player_id=PLAYER,
                as_of=as_of,
                value_eur=Decimal("120000000"),
                ingested_at=ingested_at,
                sources=(source,),
            )

        assert valuation(date(2025, 1, 1)).canonical_id != valuation(date(2025, 7, 1)).canonical_id

    def test_event_time_anchors_a_dated_fact_to_midnight_utc(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        value = MarketValue(
            player_id=PLAYER,
            as_of=date(2025, 1, 1),
            value_eur=Decimal("120000000"),
            ingested_at=ingested_at,
            sources=(source,),
        )

        assert value.event_time == datetime(2025, 1, 1, tzinfo=UTC)

    def test_a_negative_valuation_is_rejected(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        with pytest.raises(ValidationError):
            MarketValue(
                player_id=PLAYER,
                as_of=date(2025, 1, 1),
                value_eur=Decimal("-1"),
                ingested_at=ingested_at,
                sources=(source,),
            )


class TestTransferEvent:
    def _transfer(
        self, source: SourceRef, ingested_at: datetime, **kwargs: object
    ) -> TransferEvent:
        defaults: dict[str, object] = {
            "player_id": PLAYER,
            "transfer_date": date(2025, 7, 1),
            "from_team_id": ARSENAL,
            "to_team_id": CHELSEA,
            "ingested_at": ingested_at,
            "sources": (source,),
        }
        return TransferEvent(**{**defaults, **kwargs})  # type: ignore[arg-type]

    def test_transfer_type_defaults_to_unknown_rather_than_guessing(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Providers frequently report a move without classifying it, and a
        # loan misread as permanent changes what a squad looked like on a date.
        assert self._transfer(source, ingested_at).transfer_type is TransferType.UNKNOWN

    def test_an_undisclosed_fee_is_distinct_from_a_free_transfer(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Averaging the two together would be wrong in both directions.
        undisclosed = self._transfer(source, ingested_at, fee_eur=None)
        free = self._transfer(
            source, ingested_at, fee_eur=Decimal("0"), transfer_type=TransferType.FREE
        )

        assert undisclosed.fee_eur is None
        assert free.fee_eur == Decimal("0")

    def test_either_end_of_a_move_may_be_absent(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # A player arriving from outside our competition scope has no
        # resolvable origin; a retirement has no destination.
        arriving = self._transfer(source, ingested_at, from_team_id=None)
        retiring = self._transfer(
            source, ingested_at, to_team_id=None, transfer_type=TransferType.RETIREMENT
        )

        assert arriving.from_team_id is None
        assert retiring.to_team_id is None

    def test_a_loan_and_its_return_are_separate_events(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        out = self._transfer(source, ingested_at, transfer_type=TransferType.LOAN)
        back = self._transfer(
            source,
            ingested_at,
            from_team_id=CHELSEA,
            to_team_id=ARSENAL,
            transfer_type=TransferType.LOAN_RETURN,
        )

        assert out.canonical_id != back.canonical_id

    def test_event_time_anchors_a_dated_fact_to_midnight_utc(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        assert self._transfer(source, ingested_at).event_time == datetime(2025, 7, 1, tzinfo=UTC)


class TestWeatherObservation:
    def _weather(
        self, source: SourceRef, ingested_at: datetime, **kwargs: object
    ) -> WeatherObservation:
        defaults: dict[str, object] = {
            "fixture_id": FIXTURE,
            "venue_id": VENUE,
            "observed_at": KICKOFF,
            "temperature_c": 18.5,
            "ingested_at": ingested_at,
            "sources": (source,),
        }
        return WeatherObservation(**{**defaults, **kwargs})  # type: ignore[arg-type]

    def test_forecasts_and_observations_coexist_as_a_series(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # A forecast retrieved days ahead and a reading taken at kickoff are
        # different facts about different instants. Holding both is what lets
        # a model use only the forecast that existed at prediction time.
        forecast = self._weather(
            source, ingested_at, observed_at=datetime(2025, 8, 14, 12, 0, tzinfo=UTC)
        )
        at_kickoff = self._weather(source, ingested_at, observed_at=KICKOFF)

        assert forecast.canonical_id != at_kickoff.canonical_id

    def test_event_time_is_the_observation_instant(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        assert self._weather(source, ingested_at).event_time == KICKOFF

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("temperature_c", -80.0),
            ("temperature_c", 80.0),
            ("wind_kph", -5.0),
            ("precipitation_mm", -1.0),
            ("humidity_pct", 120.0),
        ],
    )
    def test_impossible_readings_are_rejected(
        self, field: str, value: float, source: SourceRef, ingested_at: datetime
    ) -> None:
        with pytest.raises(ValidationError):
            self._weather(source, ingested_at, **{field: value})


class TestPlayerAvailability:
    def _availability(
        self, source: SourceRef, ingested_at: datetime, **kwargs: object
    ) -> PlayerAvailability:
        defaults: dict[str, object] = {
            "player_id": PLAYER,
            "team_id": ARSENAL,
            "status": PlayerAvailabilityStatus.INJURED,
            "as_of": KICKOFF,
            "ingested_at": ingested_at,
            "sources": (source,),
        }
        return PlayerAvailability(**{**defaults, **kwargs})  # type: ignore[arg-type]

    def test_event_time_is_the_status_instant(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        assert self._availability(source, ingested_at).event_time == KICKOFF

    def test_a_status_change_is_a_new_record_not_an_overwrite(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Two statuses for the same player at different instants are two
        # distinct facts in the series, matching TeamRating's own precedent.
        injured = self._availability(source, ingested_at, as_of=KICKOFF)
        later = self._availability(
            source,
            ingested_at,
            as_of=datetime(2025, 8, 20, tzinfo=UTC),
            status=PlayerAvailabilityStatus.AVAILABLE,
        )

        assert injured.canonical_id != later.canonical_id

    def test_reason_and_chance_of_playing_are_optional(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        availability = self._availability(source, ingested_at)

        assert availability.reason is None
        assert availability.chance_of_playing_pct is None

    def test_an_out_of_range_chance_of_playing_is_rejected(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        with pytest.raises(ValidationError):
            self._availability(source, ingested_at, chance_of_playing_pct=101.0)


class TestRefereeMatchStats:
    def _stats(
        self, source: SourceRef, ingested_at: datetime, **kwargs: object
    ) -> RefereeMatchStats:
        defaults: dict[str, object] = {
            "fixture_id": FIXTURE,
            "referee_id": REFEREE,
            "referee_name": "Michael Oliver",
            "kickoff_utc": KICKOFF,
            "ingested_at": ingested_at,
            "sources": (source,),
        }
        return RefereeMatchStats(**{**defaults, **kwargs})  # type: ignore[arg-type]

    def test_event_time_is_kickoff(self, source: SourceRef, ingested_at: datetime) -> None:
        assert self._stats(source, ingested_at).event_time == KICKOFF

    def test_natural_key_is_the_fixture_alone(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # One row per match, not per team -- a second row for the same
        # fixture (even under a different referee_name typo) collides.
        first = self._stats(source, ingested_at)
        second = self._stats(source, ingested_at, referee_name="M. Oliver")

        assert first.canonical_id == second.canonical_id

    def test_card_and_foul_counts_are_optional(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        stats = self._stats(source, ingested_at)

        assert stats.home_yellow_cards is None
        assert stats.away_yellow_cards is None
        assert stats.home_red_cards is None
        assert stats.away_red_cards is None
        assert stats.home_fouls is None
        assert stats.away_fouls is None

    def test_card_and_foul_counts_pass_through_when_present(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        stats = self._stats(
            source,
            ingested_at,
            home_yellow_cards=2,
            away_yellow_cards=3,
            home_red_cards=0,
            away_red_cards=1,
            home_fouls=10,
            away_fouls=12,
        )

        assert stats.home_yellow_cards == 2
        assert stats.away_yellow_cards == 3
        assert stats.home_red_cards == 0
        assert stats.away_red_cards == 1
        assert stats.home_fouls == 10
        assert stats.away_fouls == 12

    @pytest.mark.parametrize(
        "field",
        [
            "home_yellow_cards",
            "away_yellow_cards",
            "home_red_cards",
            "away_red_cards",
            "home_fouls",
            "away_fouls",
        ],
    )
    def test_a_negative_count_is_rejected(
        self, field: str, source: SourceRef, ingested_at: datetime
    ) -> None:
        with pytest.raises(ValidationError):
            self._stats(source, ingested_at, **{field: -1})

    def test_an_empty_referee_name_is_rejected(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        with pytest.raises(ValidationError):
            self._stats(source, ingested_at, referee_name="")

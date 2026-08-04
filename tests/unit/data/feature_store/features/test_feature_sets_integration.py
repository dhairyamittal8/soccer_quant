"""End-to-end integration tests for M4.5's, M5's, and M7's production
feature sets.

Wires each feature module against the *real* DuckDB+Parquet Silver
backends (M3) and the real Gold `DuckDbParquetFeatureStore` (M4) — not the
in-memory fakes each module's own unit tests use — through
`build_feature_frame` (or, for `xg_form`, its own equivalent build wiring —
see that module's docstring for why it has one), proving automatic
definition registration, publishing, and point-in-time-correct retrieval
compose correctly for each feature set. `market_odds` additionally proves
the event-time bound it needs on top of `as_of`, since its two odds
snapshots share an `ingested_at`. No live external service is
involved (DuckDB/Parquet run in-process against `tmp_path`), so these do
not carry the `integration` marker reserved for tests requiring one (e.g.
Postgres).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from soccer_quant.core.exceptions import ImmutabilityError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.data.feature_store.duckdb_parquet import DuckDbParquetFeatureStore
from soccer_quant.data.feature_store.features import (
    build_feature_frame,
    elo,
    home_away,
    market_odds,
    player_availability,
    recent_form,
    referee_form,
    rest_and_scheduling,
    weather_impact,
    xg_form,
)
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.observations import (
    MatchTeamStats,
    PlayerAvailability,
    PlayerAvailabilityStatus,
    RefereeMatchStats,
    TeamRating,
    WeatherObservation,
)
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository

BASE = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
AS_OF = datetime(2026, 6, 1, tzinfo=UTC)
LATE = datetime(2026, 12, 1, tzinfo=UTC)  # after AS_OF


class InMemoryFeatureDefinitionRepository:
    def __init__(self) -> None:
        self._definitions: dict[tuple[str, str], FeatureDefinition] = {}

    def register(self, definition: FeatureDefinition) -> None:
        key = (definition.name, definition.version)
        existing = self._definitions.get(key)
        if existing is not None:
            if existing != definition:
                raise ImmutabilityError(f"{key} already registered differently")
            return
        self._definitions[key] = definition

    def get(self, name: str, version: str) -> FeatureDefinition | None:
        return self._definitions.get((name, version))

    def require(self, name: str, version: str) -> FeatureDefinition:
        definition = self.get(name, version)
        assert definition is not None
        return definition

    def latest(self, name: str) -> FeatureDefinition | None:
        matching = [d for d in self._definitions.values() if d.name == name]
        return max(matching, key=lambda d: d.created_at) if matching else None


class TestRecentFormEndToEnd:
    def test_form_is_published_to_gold_and_readable_point_in_time_correctly(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        early = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([early])
        results.add_all([make_result(early, 2, 0)])
        # A second win, ingested after AS_OF — must not affect the build.
        late_fixture = make_fixture(
            "Arsenal", "Chelsea", BASE + timedelta(weeks=1), ingested_at=LATE
        )
        fixtures.add_all([late_fixture])
        results.add_all([make_result(late_fixture, 3, 0, ingested_at=LATE)])

        definitions = InMemoryFeatureDefinitionRepository()
        frame = build_feature_frame(
            recent_form.DEFINITION,
            recent_form.compute,
            fixtures=fixtures,
            results=results,
            definitions=definitions,
            entity_ids=[arsenal],
            as_of=AS_OF,
        )

        store = DuckDbParquetFeatureStore(tmp_path, recent_form.NAME, recent_form.VERSION)
        store.write_frame(frame)

        assert definitions.require(recent_form.NAME, recent_form.VERSION) == recent_form.DEFINITION

        served = store.get_features([arsenal], AS_OF)
        row = served.get(arsenal)
        assert row is not None
        assert row.values["form_points_last5"] == 3.0  # only the early win
        assert row.values["goals_for_last10"] == 2.0

    def test_rebuilding_at_the_same_as_of_does_not_duplicate_gold_rows(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 1, 0)])
        definitions = InMemoryFeatureDefinitionRepository()
        store = DuckDbParquetFeatureStore(tmp_path, recent_form.NAME, recent_form.VERSION)

        for _ in range(2):
            frame = build_feature_frame(
                recent_form.DEFINITION,
                recent_form.compute,
                fixtures=fixtures,
                results=results,
                definitions=definitions,
                entity_ids=[arsenal],
                as_of=AS_OF,
            )
            store.write_frame(frame)  # must not raise on the second call

        served = store.get_features([arsenal], AS_OF)
        assert len(served.rows) == 1


class TestRestAndSchedulingEndToEnd:
    def test_published_and_readable_point_in_time_correctly(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        early = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([early])
        results.add_all([make_result(early, 2, 0)])
        # Ingested after AS_OF — must not affect the build.
        late_fixture = make_fixture(
            "Arsenal", "Chelsea", BASE + timedelta(weeks=1), ingested_at=LATE
        )
        fixtures.add_all([late_fixture])
        results.add_all([make_result(late_fixture, 3, 0, ingested_at=LATE)])

        definitions = InMemoryFeatureDefinitionRepository()
        frame = build_feature_frame(
            rest_and_scheduling.DEFINITION,
            rest_and_scheduling.compute,
            fixtures=fixtures,
            results=results,
            definitions=definitions,
            entity_ids=[arsenal],
            as_of=AS_OF,
        )

        store = DuckDbParquetFeatureStore(
            tmp_path, rest_and_scheduling.NAME, rest_and_scheduling.VERSION
        )
        store.write_frame(frame)

        assert (
            definitions.require(rest_and_scheduling.NAME, rest_and_scheduling.VERSION)
            == rest_and_scheduling.DEFINITION
        )

        served = store.get_features([arsenal], AS_OF)
        row = served.get(arsenal)
        assert row is not None
        # Only `early` (5 months before AS_OF) is visible; `late_fixture` was
        # ingested after AS_OF, so it must not shorten the measured rest gap.
        expected_days = (AS_OF - early.kickoff_utc).total_seconds() / 86400.0
        assert row.values["days_since_previous_match"] == expected_days
        assert row.values["fixture_congestion_14d"] == 0.0


class TestHomeAwayEndToEnd:
    def test_form_is_published_to_gold_and_readable_point_in_time_correctly(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
    ) -> None:
        home_win = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([home_win])
        results.add_all([make_result(home_win, 2, 0)])
        # A second, better home win, ingested after AS_OF — must not affect the build.
        late_fixture = make_fixture(
            "Arsenal", "Chelsea", BASE + timedelta(weeks=1), ingested_at=LATE
        )
        fixtures.add_all([late_fixture])
        results.add_all([make_result(late_fixture, 9, 0, ingested_at=LATE)])

        definitions = InMemoryFeatureDefinitionRepository()
        frame = build_feature_frame(
            home_away.DEFINITION,
            home_away.compute,
            fixtures=fixtures,
            results=results,
            definitions=definitions,
            entity_ids=[arsenal],
            as_of=AS_OF,
        )

        store = DuckDbParquetFeatureStore(tmp_path, home_away.NAME, home_away.VERSION)
        store.write_frame(frame)

        assert definitions.require(home_away.NAME, home_away.VERSION) == home_away.DEFINITION

        served = store.get_features([arsenal], AS_OF)
        row = served.get(arsenal)
        assert row is not None
        assert row.values["home_ppg"] == 3.0  # only the early win
        assert row.values["home_goals_for_avg"] == 2.0
        assert row.values["away_ppg"] is None  # no away history at all


class TestEloEndToEnd:
    def test_ratings_are_published_to_gold_and_readable_point_in_time_correctly(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        ratings: RecordRepository[TeamRating],
        make_fixture: Callable[..., Fixture],
        make_rating: Callable[..., TeamRating],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([fixture])
        ratings.add_all(
            [
                make_rating("Arsenal", date(2025, 12, 1), 1900.0),
                make_rating("Chelsea", date(2025, 12, 1), 1800.0),
                # A later, higher Arsenal rating, ingested after AS_OF —
                # must not affect the build.
                make_rating("Arsenal", date(2026, 1, 15), 2100.0, ingested_at=LATE),
            ]
        )

        definitions = InMemoryFeatureDefinitionRepository()
        frame = build_feature_frame(
            elo.DEFINITION,
            elo.compute,
            fixtures=fixtures,
            results=ratings,
            definitions=definitions,
            entity_ids=[fixture.canonical_id],
            as_of=AS_OF,
        )

        store = DuckDbParquetFeatureStore(tmp_path, elo.NAME, elo.VERSION)
        store.write_frame(frame)

        assert definitions.require(elo.NAME, elo.VERSION) == elo.DEFINITION

        served = store.get_features([fixture.canonical_id], AS_OF)
        row = served.get(fixture.canonical_id)
        assert row is not None
        assert row.values["home_elo"] == 1900.0  # not the later, unseen 2100.0
        assert row.values["away_elo"] == 1800.0
        assert row.values["elo_diff"] == 100.0


class TestXgFormEndToEnd:
    def test_xg_form_is_published_to_gold_and_readable_point_in_time_correctly(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        early = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([early])
        results.add_all([make_result(early, 2, 1)])
        stats.add_all(
            [
                make_match_team_stats(
                    early, "Arsenal", is_home=True, expected_goals=1.4, expected_goals_against=0.6
                )
            ]
        )
        # A second match, ingested after AS_OF — must not affect the build.
        late_fixture = make_fixture(
            "Arsenal", "Chelsea", BASE + timedelta(weeks=1), ingested_at=LATE
        )
        fixtures.add_all([late_fixture])
        results.add_all([make_result(late_fixture, 4, 0, ingested_at=LATE)])
        stats.add_all(
            [
                make_match_team_stats(
                    late_fixture,
                    "Arsenal",
                    is_home=True,
                    expected_goals=3.0,
                    expected_goals_against=0.1,
                    ingested_at=LATE,
                )
            ]
        )

        definitions = InMemoryFeatureDefinitionRepository()
        frame = xg_form.build_feature_frame(
            stats=stats,
            results=results,
            definitions=definitions,
            entity_ids=[arsenal],
            as_of=AS_OF,
        )

        store = DuckDbParquetFeatureStore(tmp_path, xg_form.NAME, xg_form.VERSION)
        store.write_frame(frame)

        assert definitions.require(xg_form.NAME, xg_form.VERSION) == xg_form.DEFINITION

        served = store.get_features([arsenal], AS_OF)
        row = served.get(arsenal)
        assert row is not None
        assert row.values["xg_for_last5"] == pytest.approx(1.4)  # only the early match
        assert row.values["goals_minus_xg_last10"] == pytest.approx(0.6)  # 2 - 1.4

    def test_rebuilding_at_the_same_as_of_does_not_duplicate_gold_rows(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        results: RecordRepository[MatchResult],
        stats: RecordRepository[MatchTeamStats],
        arsenal: CanonicalId,
        make_fixture: Callable[..., Fixture],
        make_result: Callable[..., MatchResult],
        make_match_team_stats: Callable[..., MatchTeamStats],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([fixture])
        results.add_all([make_result(fixture, 1, 0)])
        stats.add_all(
            [
                make_match_team_stats(
                    fixture, "Arsenal", is_home=True, expected_goals=0.9, expected_goals_against=0.4
                )
            ]
        )
        definitions = InMemoryFeatureDefinitionRepository()
        store = DuckDbParquetFeatureStore(tmp_path, xg_form.NAME, xg_form.VERSION)

        for _ in range(2):
            frame = xg_form.build_feature_frame(
                stats=stats,
                results=results,
                definitions=definitions,
                entity_ids=[arsenal],
                as_of=AS_OF,
            )
            store.write_frame(frame)  # must not raise on the second call

        served = store.get_features([arsenal], AS_OF)
        assert len(served.rows) == 1


class TestPlayerAvailabilityEndToEnd:
    def test_availability_is_published_to_gold_and_readable_point_in_time_correctly(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        availability: RecordRepository[PlayerAvailability],
        arsenal: CanonicalId,
        make_player_availability: Callable[..., PlayerAvailability],
    ) -> None:
        availability.add_all(
            [
                make_player_availability(
                    "Saliba", "Arsenal", PlayerAvailabilityStatus.INJURED, BASE
                ),
                # A later status, ingested after AS_OF -- must not affect the build.
                make_player_availability(
                    "Saliba",
                    "Arsenal",
                    PlayerAvailabilityStatus.AVAILABLE,
                    BASE + timedelta(weeks=1),
                    ingested_at=LATE,
                ),
            ]
        )

        definitions = InMemoryFeatureDefinitionRepository()
        # player_availability reuses build_feature_frame directly, its
        # transform simply ignoring the Fixture view -- proving that wiring
        # choice works against the real Gold backend too.
        frame = build_feature_frame(
            player_availability.DEFINITION,
            player_availability.compute,
            fixtures=fixtures,
            results=availability,
            definitions=definitions,
            entity_ids=[arsenal],
            as_of=AS_OF,
        )

        store = DuckDbParquetFeatureStore(
            tmp_path, player_availability.NAME, player_availability.VERSION
        )
        store.write_frame(frame)

        assert (
            definitions.require(player_availability.NAME, player_availability.VERSION)
            == player_availability.DEFINITION
        )

        served = store.get_features([arsenal], AS_OF)
        row = served.get(arsenal)
        assert row is not None
        # Only the INJURED status is visible; the later AVAILABLE status was
        # ingested after AS_OF.
        assert row.values["players_injured"] == 1.0
        assert row.values["players_unavailable_total"] == 1.0


class TestWeatherImpactEndToEnd:
    def test_weather_is_published_to_gold_and_readable_point_in_time_correctly(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
        make_weather_observation: Callable[..., WeatherObservation],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([fixture])
        weather.add_all(
            [
                make_weather_observation(fixture, BASE, temperature_c=18.0, wind_kph=35.0),
                # A later, unseen reading, ingested after AS_OF -- must not
                # affect the build.
                make_weather_observation(
                    fixture, BASE, temperature_c=5.0, wind_kph=5.0, ingested_at=LATE
                ),
            ]
        )

        definitions = InMemoryFeatureDefinitionRepository()
        # weather_impact reuses build_feature_frame's existing Fixture-plus-
        # one-other generic directly, same shape elo.py already uses.
        frame = build_feature_frame(
            weather_impact.DEFINITION,
            weather_impact.compute,
            fixtures=fixtures,
            results=weather,
            definitions=definitions,
            entity_ids=[fixture.canonical_id],
            as_of=AS_OF,
        )

        store = DuckDbParquetFeatureStore(tmp_path, weather_impact.NAME, weather_impact.VERSION)
        store.write_frame(frame)

        assert (
            definitions.require(weather_impact.NAME, weather_impact.VERSION)
            == weather_impact.DEFINITION
        )

        served = store.get_features([fixture.canonical_id], AS_OF)
        row = served.get(fixture.canonical_id)
        assert row is not None
        assert row.values["temperature_c"] == 18.0  # not the later, unseen 5.0
        assert row.values["high_wind_flag"] is True


class TestRefereeFormEndToEnd:
    def test_referee_form_is_published_to_gold_and_readable_point_in_time_correctly(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        referee_stats: RecordRepository[RefereeMatchStats],
        make_fixture: Callable[..., Fixture],
        make_referee_match_stats: Callable[..., RefereeMatchStats],
        referee_id: Callable[[str], CanonicalId],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([fixture])
        oliver_id = referee_id("Michael Oliver")
        referee_stats.add_all(
            [
                make_referee_match_stats(
                    fixture, "Michael Oliver", home_yellow_cards=3, away_yellow_cards=1
                ),
                # A second match for the same referee, ingested after AS_OF
                # -- must not affect the build.
                make_referee_match_stats(
                    make_fixture("Liverpool", "Everton", BASE + timedelta(weeks=1)),
                    "Michael Oliver",
                    home_yellow_cards=6,
                    away_yellow_cards=6,
                    ingested_at=LATE,
                ),
            ]
        )

        definitions = InMemoryFeatureDefinitionRepository()
        # referee_form reuses build_feature_frame directly, its transform
        # simply ignoring the Fixture view -- the same wiring choice
        # player_availability makes, proven here against the real Gold
        # backend too.
        frame = build_feature_frame(
            referee_form.DEFINITION,
            referee_form.compute,
            fixtures=fixtures,
            results=referee_stats,
            definitions=definitions,
            entity_ids=[oliver_id],
            as_of=AS_OF,
        )

        store = DuckDbParquetFeatureStore(tmp_path, referee_form.NAME, referee_form.VERSION)
        store.write_frame(frame)

        assert (
            definitions.require(referee_form.NAME, referee_form.VERSION) == referee_form.DEFINITION
        )

        served = store.get_features([oliver_id], AS_OF)
        row = served.get(oliver_id)
        assert row is not None
        # Only the first match is visible; the second was ingested after AS_OF.
        assert row.values["matches_officiated_count"] == 1.0
        assert row.values["avg_yellow_cards_per_match"] == 4.0


class TestMarketOddsEndToEnd:
    def test_market_odds_is_published_to_gold_and_readable_point_in_time_correctly(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        make_fixture: Callable[..., Fixture],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([fixture])
        pre_closing = BASE - timedelta(days=1)
        odds.add_all(make_book(fixture, "Bet365", (2.0, 4.0, 4.0), pre_closing))
        odds.add_all(make_book(fixture, "Pinnacle", (2.0, 4.0, 4.0), pre_closing))
        # The closing snapshot, observed at kickoff and ingested in the same
        # batch as the pre-closing one -- the shape a season CSV actually
        # produces. It must not reach a pre-match feature even though AS_OF
        # is months later and knowledge time cannot tell the two apart.
        odds.add_all(make_book(fixture, "Bet365", (1.10, 12.0, 20.0), BASE))

        definitions = InMemoryFeatureDefinitionRepository()
        # market_odds reuses build_feature_frame's Fixture-plus-one-other
        # generic directly, the same shape weather_impact and elo use.
        frame = build_feature_frame(
            market_odds.DEFINITION,
            market_odds.compute,
            fixtures=fixtures,
            results=odds,
            definitions=definitions,
            entity_ids=[fixture.canonical_id],
            as_of=AS_OF,
        )

        store = DuckDbParquetFeatureStore(tmp_path, market_odds.NAME, market_odds.VERSION)
        store.write_frame(frame)

        assert definitions.require(market_odds.NAME, market_odds.VERSION) == market_odds.DEFINITION

        served = store.get_features([fixture.canonical_id], AS_OF)
        row = served.get(fixture.canonical_id)
        assert row is not None
        assert row.values["book_count"] == 2
        # The pre-closing consensus (2.0/4.0/4.0 is a zero-margin book), not
        # the closing line's 1.10 home price.
        assert row.values["consensus_prob_home"] == pytest.approx(0.5)
        assert row.values["best_price_home"] == 2.0
        assert row.values["overround"] == pytest.approx(0.0)

    def test_a_fixture_priced_only_at_kickoff_yields_no_pre_match_row(
        self,
        tmp_path: Path,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        make_fixture: Callable[..., Fixture],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        # An older season file carries no closing columns and, for some
        # rows, no usable pre-closing ones either. Producing no row is the
        # honest outcome; inventing one from the closing line is the failure
        # this asserts against.
        fixture = make_fixture("Arsenal", "Chelsea", BASE)
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), BASE))

        definitions = InMemoryFeatureDefinitionRepository()
        frame = build_feature_frame(
            market_odds.DEFINITION,
            market_odds.compute,
            fixtures=fixtures,
            results=odds,
            definitions=definitions,
            entity_ids=[fixture.canonical_id],
            as_of=AS_OF,
        )

        store = DuckDbParquetFeatureStore(tmp_path, market_odds.NAME, market_odds.VERSION)
        store.write_frame(frame)

        assert store.get_features([fixture.canonical_id], AS_OF).get(fixture.canonical_id) is None

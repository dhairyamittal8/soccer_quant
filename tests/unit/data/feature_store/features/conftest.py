"""Shared fixtures for the feature_store.features test suite.

Scoped to this subdirectory rather than the root conftest: every test file
here needs the same in-memory `RecordRepository` fake and the same
`Fixture`/`MatchResult` builders, since they all exercise the same
Fixture+MatchResult join (`match_history.team_match_history`).
`test_elo.py` additionally needs a `TeamRating` builder, `test_xg_form.py`
a `MatchTeamStats` builder, `test_player_availability.py` a
`PlayerAvailability` builder, `test_weather_impact.py` a
`WeatherObservation` builder, `test_referee_form.py` a
`RefereeMatchStats` builder, and `test_market_book.py`/`test_market_odds.py`
an `OddsQuote` builder, sharing the same in-memory repository fake rather
than a second one each.

Test directories have no `__init__.py` (root conftest's own docstring), so
a test module cannot import this file by dotted path — everything a test
file needs from here is exposed as a fixture, including the builder
*functions* (`make_fixture`/`make_result`), via the standard
factory-as-fixture pattern, rather than as plain module-level names.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import ImmutabilityError, RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.feature_store.registry import (
    FeatureDefinition,
    FeatureDefinitionRepository,
)
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.observations import (
    MatchTeamStats,
    PlayerAvailability,
    PlayerAvailabilityStatus,
    RefereeMatchStats,
    TeamRating,
    WeatherObservation,
)
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.data.storage.ports import RecordRepository

PROVIDER_ID = "fake_provider"
COMPETITION_ID = derive_canonical_id(EntityType.COMPETITION, "Test League", "TST")
SEASON_ID = derive_canonical_id(EntityType.SEASON, COMPETITION_ID, "2025-2026")


class InMemoryRecordRepository[RecordT: CanonicalRecord]:
    """A minimal `RecordRepository[RecordT]` — no bitemporal conflict
    checks, since these tests only ever write each fixture/result once.
    """

    def __init__(self) -> None:
        self._records: list[RecordT] = []

    def add_all(self, records: Iterable[RecordT]) -> int:
        added = list(records)
        self._records.extend(added)
        return len(added)

    def get(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT | None:
        candidates = [
            r
            for r in self._records
            if r.canonical_id == canonical_id and (known_at is None or r.ingested_at <= known_at)
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda r: (r.record_version, r.ingested_at))

    def require(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT:
        record = self.get(canonical_id, known_at=known_at)
        assert record is not None
        return record

    def iter_records(self, *, known_at: datetime | None = None) -> Iterator[RecordT]:
        seen: set[CanonicalId] = set()
        for record in sorted(self._records, key=lambda r: r.ingested_at, reverse=True):
            if known_at is not None and record.ingested_at > known_at:
                continue
            if record.canonical_id in seen:
                continue
            seen.add(record.canonical_id)
            yield record


def _team_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.TEAM, name)


@pytest.fixture
def fixtures() -> RecordRepository[Fixture]:
    return InMemoryRecordRepository[Fixture]()


@pytest.fixture
def results() -> RecordRepository[MatchResult]:
    return InMemoryRecordRepository[MatchResult]()


@pytest.fixture
def ratings() -> RecordRepository[TeamRating]:
    return InMemoryRecordRepository[TeamRating]()


@pytest.fixture
def stats() -> RecordRepository[MatchTeamStats]:
    return InMemoryRecordRepository[MatchTeamStats]()


@pytest.fixture
def availability() -> RecordRepository[PlayerAvailability]:
    return InMemoryRecordRepository[PlayerAvailability]()


@pytest.fixture
def weather() -> RecordRepository[WeatherObservation]:
    return InMemoryRecordRepository[WeatherObservation]()


@pytest.fixture
def referee_stats() -> RecordRepository[RefereeMatchStats]:
    return InMemoryRecordRepository[RefereeMatchStats]()


@pytest.fixture
def odds() -> RecordRepository[OddsQuote]:
    return InMemoryRecordRepository[OddsQuote]()


class InMemoryFeatureDefinitionRepository:
    """A `FeatureDefinitionRepository` fake with the real immutability
    contract: re-registering an identical definition is a no-op, a
    conflicting one raises.

    Both halves matter to a feature-set test. The no-op half is what makes
    `build_feature_frame`'s register-on-every-build safe to call from a
    scheduled rebuild; the raising half is what would catch a definition
    whose `created_at` drifted (a `datetime.now()` default, say), which is
    the exact mistake every `_DEFINED_AT` constant in the feature modules
    exists to prevent.
    """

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
        if definition is None:
            raise RecordNotFoundError(f"no definition {name} v{version}")
        return definition

    def latest(self, name: str) -> FeatureDefinition | None:
        matching = [d for d in self._definitions.values() if d.name == name]
        return max(matching, key=lambda d: d.created_at) if matching else None


@pytest.fixture
def definitions() -> FeatureDefinitionRepository:
    return InMemoryFeatureDefinitionRepository()


@pytest.fixture
def arsenal() -> CanonicalId:
    return _team_id("Arsenal")


@pytest.fixture
def chelsea() -> CanonicalId:
    return _team_id("Chelsea")


@pytest.fixture
def liverpool() -> CanonicalId:
    return _team_id("Liverpool")


@pytest.fixture
def team_id() -> Callable[[str], CanonicalId]:
    return _team_id


@pytest.fixture
def make_fixture() -> Callable[..., Fixture]:
    def _make(
        home: str,
        away: str,
        kickoff_utc: datetime,
        *,
        ingested_at: datetime | None = None,
        status: MatchStatus = MatchStatus.FINISHED,
        venue_id: CanonicalId | None = None,
    ) -> Fixture:
        return Fixture(
            competition_id=COMPETITION_ID,
            season_id=SEASON_ID,
            home_team_id=_team_id(home),
            away_team_id=_team_id(away),
            venue_id=venue_id,
            kickoff_utc=kickoff_utc,
            status=status,
            ingested_at=ingested_at or kickoff_utc,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=f"{home}-{away}-{kickoff_utc.date()}",
                    retrieved_at=ingested_at or kickoff_utc,
                ),
            ),
        )

    return _make


@pytest.fixture
def make_result() -> Callable[..., MatchResult]:
    def _make(
        fixture: Fixture,
        home_goals: int,
        away_goals: int,
        *,
        ingested_at: datetime | None = None,
        status: MatchStatus = MatchStatus.FINISHED,
    ) -> MatchResult:
        when = ingested_at or fixture.kickoff_utc
        return MatchResult(
            fixture_id=fixture.canonical_id,
            kickoff_utc=fixture.kickoff_utc,
            full_time=Score(home=home_goals, away=away_goals),
            status=status,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=str(fixture.canonical_id),
                    retrieved_at=when,
                ),
            ),
        )

    return _make


@pytest.fixture
def make_match_team_stats() -> Callable[..., MatchTeamStats]:
    def _make(
        fixture: Fixture,
        team: str,
        *,
        is_home: bool,
        expected_goals: float,
        expected_goals_against: float,
        ingested_at: datetime | None = None,
    ) -> MatchTeamStats:
        when = ingested_at or fixture.kickoff_utc
        return MatchTeamStats(
            fixture_id=fixture.canonical_id,
            team_id=_team_id(team),
            kickoff_utc=fixture.kickoff_utc,
            is_home=is_home,
            expected_goals=expected_goals,
            expected_goals_against=expected_goals_against,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=f"{fixture.canonical_id}-{team}",
                    retrieved_at=when,
                ),
            ),
        )

    return _make


@pytest.fixture
def make_rating() -> Callable[..., TeamRating]:
    def _make(
        team: str,
        as_of: date,
        rating: float,
        *,
        ingested_at: datetime | None = None,
        rating_system: str = "clubelo",
    ) -> TeamRating:
        when = ingested_at or datetime.combine(as_of, datetime.min.time(), tzinfo=UTC)
        return TeamRating(
            team_id=_team_id(team),
            rating_system=rating_system,
            as_of=as_of,
            rating=rating,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=f"{team}-{as_of}",
                    retrieved_at=when,
                ),
            ),
        )

    return _make


def _player_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.PLAYER, name)


@pytest.fixture
def player_id() -> Callable[[str], CanonicalId]:
    return _player_id


@pytest.fixture
def make_player_availability() -> Callable[..., PlayerAvailability]:
    def _make(
        player: str,
        team: str,
        status: PlayerAvailabilityStatus,
        as_of: datetime,
        *,
        reason: str | None = None,
        chance_of_playing_pct: float | None = None,
        ingested_at: datetime | None = None,
    ) -> PlayerAvailability:
        when = ingested_at or as_of
        return PlayerAvailability(
            player_id=_player_id(player),
            team_id=_team_id(team),
            status=status,
            as_of=as_of,
            reason=reason,
            chance_of_playing_pct=chance_of_playing_pct,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=f"{player}-{as_of.isoformat()}",
                    retrieved_at=when,
                ),
            ),
        )

    return _make


_TEST_VENUE_ID = derive_canonical_id(EntityType.VENUE, "Test Venue")


@pytest.fixture
def make_weather_observation() -> Callable[..., WeatherObservation]:
    def _make(
        fixture: Fixture,
        observed_at: datetime,
        *,
        temperature_c: float | None = None,
        wind_kph: float | None = None,
        precipitation_mm: float | None = None,
        humidity_pct: float | None = None,
        ingested_at: datetime | None = None,
    ) -> WeatherObservation:
        when = ingested_at or observed_at
        return WeatherObservation(
            fixture_id=fixture.canonical_id,
            venue_id=fixture.venue_id or _TEST_VENUE_ID,
            observed_at=observed_at,
            temperature_c=temperature_c,
            wind_kph=wind_kph,
            precipitation_mm=precipitation_mm,
            humidity_pct=humidity_pct,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=f"{fixture.canonical_id}-{observed_at.isoformat()}",
                    retrieved_at=when,
                ),
            ),
        )

    return _make


@pytest.fixture
def make_odds_quote() -> Callable[..., OddsQuote]:
    """Build one Match Winner quote.

    `prices` in the market tests are written as plain floats for
    readability; they are converted to `Decimal` here via `str` rather than
    directly, since `Decimal(1.85)` carries the float's binary
    approximation and would make an exact-price assertion fail for reasons
    that have nothing to do with the code under test.
    """

    def _make(
        fixture: Fixture,
        bookmaker: str,
        selection: MatchWinnerSelection,
        price: float,
        observed_at: datetime,
        *,
        side: OddsSide = OddsSide.BACK,
        ingested_at: datetime | None = None,
    ) -> OddsQuote:
        when = ingested_at or observed_at
        return OddsQuote(
            fixture_id=fixture.canonical_id,
            bookmaker=bookmaker,
            runner=MatchWinnerRunner(selection=selection),
            side=side,
            price=Decimal(str(price)),
            observed_at=observed_at,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=(
                        f"{fixture.canonical_id}-{bookmaker}-{selection.value}-"
                        f"{observed_at.isoformat()}"
                    ),
                    retrieved_at=when,
                ),
            ),
        )

    return _make


@pytest.fixture
def make_book(make_odds_quote: Callable[..., OddsQuote]) -> Callable[..., list[OddsQuote]]:
    """Build one bookmaker's complete three-selection book in one call —
    the shape most market tests need, since an incomplete book is dropped
    by `match_winner_books` and so cannot exercise anything downstream."""

    def _make(
        fixture: Fixture,
        bookmaker: str,
        prices: tuple[float, float, float],
        observed_at: datetime,
        *,
        ingested_at: datetime | None = None,
    ) -> list[OddsQuote]:
        selections = (
            MatchWinnerSelection.HOME,
            MatchWinnerSelection.DRAW,
            MatchWinnerSelection.AWAY,
        )
        return [
            make_odds_quote(
                fixture, bookmaker, selection, price, observed_at, ingested_at=ingested_at
            )
            for selection, price in zip(selections, prices, strict=True)
        ]

    return _make


def _referee_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.REFEREE, name)


@pytest.fixture
def referee_id() -> Callable[[str], CanonicalId]:
    return _referee_id


@pytest.fixture
def make_referee_match_stats() -> Callable[..., RefereeMatchStats]:
    def _make(
        fixture: Fixture,
        referee: str,
        *,
        home_yellow_cards: int | None = None,
        away_yellow_cards: int | None = None,
        home_red_cards: int | None = None,
        away_red_cards: int | None = None,
        home_fouls: int | None = None,
        away_fouls: int | None = None,
        ingested_at: datetime | None = None,
    ) -> RefereeMatchStats:
        when = ingested_at or fixture.kickoff_utc
        return RefereeMatchStats(
            fixture_id=fixture.canonical_id,
            referee_id=_referee_id(referee),
            referee_name=referee,
            kickoff_utc=fixture.kickoff_utc,
            home_yellow_cards=home_yellow_cards,
            away_yellow_cards=away_yellow_cards,
            home_red_cards=home_red_cards,
            away_red_cards=away_red_cards,
            home_fouls=home_fouls,
            away_fouls=away_fouls,
            ingested_at=when,
            sources=(
                SourceRef(
                    provider_id=PROVIDER_ID,
                    provider_native_id=f"{fixture.canonical_id}-referee",
                    retrieved_at=when,
                ),
            ),
        )

    return _make

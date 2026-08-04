"""Tests for soccer_quant.data.feature_store.features.weather_impact.

`compute` must resolve the *latest* known observation for a fixture (not
just any observation, mirroring `WeatherObservation`'s own forecast-vs-
reading series), require the fixture itself be known, respect the
point-in-time cutoff, and derive the high-wind/wet-pitch flags correctly
-- including leaving them `None` rather than `False` when the underlying
reading is itself unknown.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from soccer_quant.core.exceptions import ImmutabilityError, RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.data.feature_store.features.build import build_feature_frame
from soccer_quant.data.feature_store.features.weather_impact import (
    DEFINITION,
    NAME,
    VERSION,
    compute,
)
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.schemas.observations import WeatherObservation
from soccer_quant.data.storage.ports import RecordRepository

T0 = datetime(2026, 1, 1, 15, 0, tzinfo=UTC)
AS_OF = datetime(2026, 6, 1, tzinfo=UTC)


def _views(
    fixtures: RecordRepository[Fixture],
    weather: RecordRepository[WeatherObservation],
    as_of: datetime = AS_OF,
) -> tuple[PointInTimeView[Fixture], PointInTimeView[WeatherObservation]]:
    return PointInTimeView(fixtures, as_of), PointInTimeView(weather, as_of)


class TestCompute:
    def test_no_fixture_returns_none(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        arsenal: CanonicalId,
    ) -> None:
        assert compute(*_views(fixtures, weather), arsenal) is None

    def test_a_fixture_with_no_observation_returns_none(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])

        assert compute(*_views(fixtures, weather), fixture.canonical_id) is None

    def test_readings_pass_through(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
        make_weather_observation: Callable[..., WeatherObservation],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        weather.add_all(
            [
                make_weather_observation(
                    fixture,
                    T0,
                    temperature_c=18.0,
                    wind_kph=15.0,
                    precipitation_mm=0.0,
                    humidity_pct=70.0,
                )
            ]
        )

        row = compute(*_views(fixtures, weather), fixture.canonical_id)

        assert row is not None
        assert row["temperature_c"] == 18.0
        assert row["wind_kph"] == 15.0
        assert row["precipitation_mm"] == 0.0
        assert row["humidity_pct"] == 70.0

    def test_the_latest_observation_is_used_not_an_earlier_forecast(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
        make_weather_observation: Callable[..., WeatherObservation],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        weather.add_all(
            [
                make_weather_observation(
                    fixture, T0 - timedelta(days=3), temperature_c=10.0  # early forecast
                ),
                make_weather_observation(fixture, T0, temperature_c=20.0),  # later, closer reading
            ]
        )

        row = compute(*_views(fixtures, weather), fixture.canonical_id)

        assert row is not None
        assert row["temperature_c"] == 20.0

    def test_high_wind_flag_is_set_above_the_threshold(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
        make_weather_observation: Callable[..., WeatherObservation],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        weather.add_all([make_weather_observation(fixture, T0, wind_kph=35.0)])

        row = compute(*_views(fixtures, weather), fixture.canonical_id)

        assert row is not None
        assert row["high_wind_flag"] is True

    def test_high_wind_flag_is_unset_below_the_threshold(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
        make_weather_observation: Callable[..., WeatherObservation],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        weather.add_all([make_weather_observation(fixture, T0, wind_kph=5.0)])

        row = compute(*_views(fixtures, weather), fixture.canonical_id)

        assert row is not None
        assert row["high_wind_flag"] is False

    def test_high_wind_flag_is_none_when_wind_is_unknown(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
        make_weather_observation: Callable[..., WeatherObservation],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        weather.add_all([make_weather_observation(fixture, T0, wind_kph=None)])

        row = compute(*_views(fixtures, weather), fixture.canonical_id)

        assert row is not None
        assert row["high_wind_flag"] is None

    def test_wet_pitch_flag_is_set_above_the_threshold(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
        make_weather_observation: Callable[..., WeatherObservation],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        weather.add_all([make_weather_observation(fixture, T0, precipitation_mm=5.0)])

        row = compute(*_views(fixtures, weather), fixture.canonical_id)

        assert row is not None
        assert row["wet_pitch_flag"] is True

    def test_wet_pitch_flag_is_none_when_precipitation_is_unknown(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
        make_weather_observation: Callable[..., WeatherObservation],
    ) -> None:
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        weather.add_all([make_weather_observation(fixture, T0, precipitation_mm=None)])

        row = compute(*_views(fixtures, weather), fixture.canonical_id)

        assert row is not None
        assert row["wet_pitch_flag"] is None

    def test_an_observation_ingested_after_as_of_is_not_seen(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
        make_weather_observation: Callable[..., WeatherObservation],
    ) -> None:
        late = datetime(2026, 12, 1, tzinfo=UTC)
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        weather.add_all(
            [make_weather_observation(fixture, T0, temperature_c=18.0, ingested_at=late)]
        )

        assert compute(*_views(fixtures, weather, AS_OF), fixture.canonical_id) is None

    def test_a_fixture_ingested_after_as_of_is_not_seen(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
        make_weather_observation: Callable[..., WeatherObservation],
    ) -> None:
        late = datetime(2026, 12, 1, tzinfo=UTC)
        fixture = make_fixture("Arsenal", "Chelsea", T0, ingested_at=late)
        fixtures.add_all([fixture])
        weather.add_all([make_weather_observation(fixture, T0, temperature_c=18.0)])

        assert compute(*_views(fixtures, weather, AS_OF), fixture.canonical_id) is None


class _InMemoryFeatureDefinitionRepository:
    """Matches `test_build.py`'s own fake exactly, so this test proves
    `weather_impact` composes with the real `FeatureDefinitionRepository`
    contract, not a weaker stand-in."""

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


class TestBuildFeatureFrameWiring:
    def test_weather_impact_reuses_the_shared_fixture_plus_one_other_wiring(
        self,
        fixtures: RecordRepository[Fixture],
        weather: RecordRepository[WeatherObservation],
        make_fixture: Callable[..., Fixture],
        make_weather_observation: Callable[..., WeatherObservation],
    ) -> None:
        # Unlike xg_form/player_availability, weather_impact needs no new
        # build wiring at all: Fixture + one other Silver type is exactly
        # build.build_feature_frame's existing generic (same shape elo.py
        # already uses).
        fixture = make_fixture("Arsenal", "Chelsea", T0)
        fixtures.add_all([fixture])
        weather.add_all([make_weather_observation(fixture, T0, temperature_c=18.0)])
        definitions = _InMemoryFeatureDefinitionRepository()

        frame = build_feature_frame(
            DEFINITION,
            compute,
            fixtures=fixtures,
            results=weather,
            definitions=definitions,
            entity_ids=[fixture.canonical_id],
            as_of=AS_OF,
        )

        assert frame.feature_set == NAME
        assert frame.feature_set_version == VERSION
        assert definitions.require(NAME, VERSION) == DEFINITION
        row = frame.get(fixture.canonical_id)
        assert row is not None
        assert row.values["temperature_c"] == 18.0

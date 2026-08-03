"""Tests for soccer_quant.data.feature_store.features.player_availability.

`compute` must count each player only once (the *latest* known status, not
every historical row), exclude other teams' players, respect the
point-in-time cutoff, and derive the continuity index correctly from how
recently each tracked player's status last changed.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from soccer_quant.core.exceptions import ImmutabilityError, RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.data.feature_store.features.build import build_feature_frame
from soccer_quant.data.feature_store.features.player_availability import (
    DEFINITION,
    NAME,
    VERSION,
    compute,
)
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.schemas.observations import PlayerAvailability, PlayerAvailabilityStatus
from soccer_quant.data.storage.ports import RecordRepository

T0 = datetime(2026, 1, 1, tzinfo=UTC)
AS_OF = datetime(2026, 1, 15, tzinfo=UTC)


def _views(
    availability: RecordRepository[PlayerAvailability],
    fixtures: RecordRepository[Fixture],
    as_of: datetime = AS_OF,
) -> tuple[PointInTimeView[Fixture], PointInTimeView[PlayerAvailability]]:
    return PointInTimeView(fixtures, as_of), PointInTimeView(availability, as_of)


class TestCompute:
    def test_no_records_returns_none(
        self,
        fixtures: RecordRepository[Fixture],
        availability: RecordRepository[PlayerAvailability],
        arsenal: CanonicalId,
    ) -> None:
        assert compute(*_views(availability, fixtures), arsenal) is None

    def test_counts_by_status(
        self,
        fixtures: RecordRepository[Fixture],
        availability: RecordRepository[PlayerAvailability],
        arsenal: CanonicalId,
        make_player_availability: Callable[..., PlayerAvailability],
    ) -> None:
        availability.add_all(
            [
                make_player_availability("Saliba", "Arsenal", PlayerAvailabilityStatus.INJURED, T0),
                make_player_availability("Timber", "Arsenal", PlayerAvailabilityStatus.INJURED, T0),
                make_player_availability(
                    "Partey", "Arsenal", PlayerAvailabilityStatus.SUSPENDED, T0
                ),
                make_player_availability("Rice", "Arsenal", PlayerAvailabilityStatus.DOUBTFUL, T0),
            ]
        )

        row = compute(*_views(availability, fixtures), arsenal)

        assert row is not None
        assert row["players_injured"] == 2.0
        assert row["players_suspended"] == 1.0
        assert row["players_doubtful"] == 1.0
        assert row["players_unavailable_total"] == 3.0

    def test_only_the_latest_status_per_player_is_counted(
        self,
        fixtures: RecordRepository[Fixture],
        availability: RecordRepository[PlayerAvailability],
        arsenal: CanonicalId,
        make_player_availability: Callable[..., PlayerAvailability],
    ) -> None:
        availability.add_all(
            [
                make_player_availability("Saliba", "Arsenal", PlayerAvailabilityStatus.INJURED, T0),
                make_player_availability(
                    "Saliba",
                    "Arsenal",
                    PlayerAvailabilityStatus.SUSPENDED,
                    T0 + timedelta(days=2),
                ),
            ]
        )

        row = compute(*_views(availability, fixtures), arsenal)

        assert row is not None
        assert row["players_injured"] == 0.0
        assert row["players_suspended"] == 1.0

    def test_players_on_other_teams_are_excluded(
        self,
        fixtures: RecordRepository[Fixture],
        availability: RecordRepository[PlayerAvailability],
        arsenal: CanonicalId,
        make_player_availability: Callable[..., PlayerAvailability],
    ) -> None:
        availability.add_all(
            [make_player_availability("Palmer", "Chelsea", PlayerAvailabilityStatus.INJURED, T0)]
        )

        assert compute(*_views(availability, fixtures), arsenal) is None

    def test_a_record_ingested_after_as_of_is_not_seen(
        self,
        fixtures: RecordRepository[Fixture],
        availability: RecordRepository[PlayerAvailability],
        arsenal: CanonicalId,
        make_player_availability: Callable[..., PlayerAvailability],
    ) -> None:
        late = datetime(2026, 12, 1, tzinfo=UTC)
        availability.add_all(
            [
                make_player_availability(
                    "Saliba",
                    "Arsenal",
                    PlayerAvailabilityStatus.INJURED,
                    T0,
                    ingested_at=late,
                )
            ]
        )

        assert compute(*_views(availability, fixtures, AS_OF), arsenal) is None

    def test_squad_continuity_is_high_with_no_recent_changes(
        self,
        fixtures: RecordRepository[Fixture],
        availability: RecordRepository[PlayerAvailability],
        arsenal: CanonicalId,
        make_player_availability: Callable[..., PlayerAvailability],
    ) -> None:
        # AS_OF is 2026-01-15; both statuses are from well over 14 days earlier.
        old = T0 - timedelta(days=30)
        availability.add_all(
            [
                make_player_availability(
                    "Saliba", "Arsenal", PlayerAvailabilityStatus.INJURED, old
                ),
                make_player_availability(
                    "Partey", "Arsenal", PlayerAvailabilityStatus.SUSPENDED, old
                ),
            ]
        )

        row = compute(*_views(availability, fixtures), arsenal)

        assert row is not None
        assert row["squad_continuity_14d"] == pytest.approx(1.0)

    def test_squad_continuity_is_low_when_everything_changed_recently(
        self,
        fixtures: RecordRepository[Fixture],
        availability: RecordRepository[PlayerAvailability],
        arsenal: CanonicalId,
        make_player_availability: Callable[..., PlayerAvailability],
    ) -> None:
        recent = AS_OF - timedelta(days=1)
        availability.add_all(
            [
                make_player_availability(
                    "Saliba", "Arsenal", PlayerAvailabilityStatus.INJURED, recent
                ),
                make_player_availability(
                    "Partey", "Arsenal", PlayerAvailabilityStatus.SUSPENDED, recent
                ),
            ]
        )

        row = compute(*_views(availability, fixtures), arsenal)

        assert row is not None
        assert row["squad_continuity_14d"] == pytest.approx(0.0)

    def test_squad_continuity_is_partial_for_a_mix(
        self,
        fixtures: RecordRepository[Fixture],
        availability: RecordRepository[PlayerAvailability],
        arsenal: CanonicalId,
        make_player_availability: Callable[..., PlayerAvailability],
    ) -> None:
        old = T0 - timedelta(days=30)
        recent = AS_OF - timedelta(days=1)
        availability.add_all(
            [
                make_player_availability(
                    "Saliba", "Arsenal", PlayerAvailabilityStatus.INJURED, old
                ),
                make_player_availability(
                    "Partey", "Arsenal", PlayerAvailabilityStatus.SUSPENDED, recent
                ),
            ]
        )

        row = compute(*_views(availability, fixtures), arsenal)

        assert row is not None
        assert row["squad_continuity_14d"] == pytest.approx(0.5)


class _InMemoryFeatureDefinitionRepository:
    """Matches `test_build.py`'s own fake exactly, so this test proves
    `player_availability` composes with the real `FeatureDefinitionRepository`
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
    def test_definition_registers_and_reused_build_feature_frame_produces_a_row(
        self,
        fixtures: RecordRepository[Fixture],
        availability: RecordRepository[PlayerAvailability],
        arsenal: CanonicalId,
        make_player_availability: Callable[..., PlayerAvailability],
    ) -> None:
        # player_availability reuses build.build_feature_frame directly
        # (its transform simply ignores the Fixture view build_feature_frame
        # always builds) -- proving that wiring choice actually works here,
        # not just that compute() is correct in isolation.
        availability.add_all(
            [make_player_availability("Saliba", "Arsenal", PlayerAvailabilityStatus.INJURED, T0)]
        )
        definitions = _InMemoryFeatureDefinitionRepository()

        frame = build_feature_frame(
            DEFINITION,
            compute,
            fixtures=fixtures,
            results=availability,
            definitions=definitions,
            entity_ids=[arsenal],
            as_of=AS_OF,
        )

        assert frame.feature_set == NAME
        assert definitions.require(NAME, VERSION) == DEFINITION
        row = frame.get(arsenal)
        assert row is not None
        assert row.values["players_injured"] == 1.0

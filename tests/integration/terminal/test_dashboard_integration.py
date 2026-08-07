"""Integration test for M14 commit 4: the dashboard driven by a real
replay through the real live trading loop, nothing stubbed except the
registry and tracker (the same exception
`tests/integration/pipelines/test_live_loop_integration.py` makes, for the
same reason -- they stand in for a database, not for behaviour).

`ReplayOddsProvider` (commit 2) publishes onto a real `EventBus`; the real
`LiveTradingLoop` (commit 3) prices and publishes real `RecommendationUpdate`s;
`TerminalState` (commit 4) aggregates them; `DashboardApp` (commit 4) renders
them. This is the one test that exercises every M14 commit's real code
together, through the same bus, with a real `Textual` render loop -- not a
mock anywhere in the middle.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from textual.widgets import DataTable, Static

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.providers.replay_odds import ReplayOddsProvider
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.pipelines.live_loop import LiveTradingLoop
from soccer_quant.registry.ports import ModelRegistryEntry
from soccer_quant.risk.gate import FixtureCorrelationLimit, RiskGate, RiskLimit
from soccer_quant.risk.staking import FractionalKelly
from soccer_quant.streaming.book import LiveOddsBook
from soccer_quant.streaming.clock import PlaybackSpeed
from soccer_quant.streaming.events import EventBus
from soccer_quant.terminal.app import (
    DashboardApp,
    FixturesPanel,
    PortfolioPanel,
    RecommendationPanel,
)
from soccer_quant.terminal.state import TerminalState

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
MODEL_VERSION = "lightgbm_match_winner-run-1"
BOOKMAKER = "IntegrationBook"
FIXTURE = derive_canonical_id(EntityType.FIXTURE, "dashboard-eval-1")

_MOVEMENT = {
    0: {"home": "1.70", "draw": "3.80", "away": "6.50"},
    1: {"home": "1.90", "draw": "3.70", "away": "5.50"},
    2: {"home": "2.20", "draw": "3.60", "away": "4.20"},
}


class StubRegistry:
    def __init__(self, entry: ModelRegistryEntry) -> None:
        self._entry = entry

    def register(self, entry: ModelRegistryEntry) -> None:  # pragma: no cover - unused
        raise NotImplementedError

    def get(self, model_version: str) -> ModelRegistryEntry | None:
        return self._entry if model_version == self._entry.model_version else None

    def require(self, model_version: str) -> ModelRegistryEntry:
        entry = self.get(model_version)
        assert entry is not None
        return entry

    def latest(self, model_family: str) -> ModelRegistryEntry | None:
        return self._entry


class StubTracker:
    def __init__(self, run: ExperimentRun) -> None:
        self._run = run

    def record(self, run: ExperimentRun) -> None:  # pragma: no cover - unused
        raise NotImplementedError

    def get(self, run_id: str) -> ExperimentRun | None:
        return self._run if run_id == self._run.run_id else None

    def require(self, run_id: str) -> ExperimentRun:
        run = self.get(run_id)
        assert run is not None
        return run

    def iter_runs(self, *, model_family: str | None = None) -> Iterator[ExperimentRun]:
        yield self._run


def _quote(selection: MatchWinnerSelection, price: str, minute: int) -> OddsQuote:
    at = BASE + timedelta(minutes=minute)
    return OddsQuote(
        fixture_id=FIXTURE,
        bookmaker=BOOKMAKER,
        runner=MatchWinnerRunner(selection=selection),
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=at,
        ingested_at=datetime(2026, 8, 1, tzinfo=UTC),
        sources=(
            SourceRef(
                provider_id="football_data_co_uk",
                provider_native_id=f"{selection.value}-{minute}",
                retrieved_at=datetime(2026, 8, 1, tzinfo=UTC),
            ),
        ),
    )


def _history() -> list[OddsQuote]:
    quotes: list[OddsQuote] = []
    for minute, prices in _MOVEMENT.items():
        quotes.append(_quote(MatchWinnerSelection.HOME, prices["home"], minute))
        quotes.append(_quote(MatchWinnerSelection.DRAW, prices["draw"], minute))
        quotes.append(_quote(MatchWinnerSelection.AWAY, prices["away"], minute))
    return quotes


def _predictions() -> tuple[Prediction, ...]:
    probabilities = {
        MatchWinnerSelection.HOME: 0.60,
        MatchWinnerSelection.DRAW: 0.25,
        MatchWinnerSelection.AWAY: 0.15,
    }
    return tuple(
        Prediction(
            fixture_id=FIXTURE,
            runner=MatchWinnerRunner(selection=selection),
            model_version=MODEL_VERSION,
            prediction_timestamp=BASE,
            predicted_probability=probability,
            confidence=0.8,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )
        for selection, probability in probabilities.items()
    )


class Wiring:
    """A real `EventBus`, `LiveOddsBook`, `LiveTradingLoop`, `TerminalState`,
    and `DashboardApp`, wired exactly as `terminal.__main__` wires them --
    only the registry and tracker are stand-ins."""

    def __init__(self) -> None:
        self.bus = EventBus()
        self.book = LiveOddsBook()
        self.loop = LiveTradingLoop(
            bus=self.bus,
            book=self.book,
            registry=StubRegistry(
                ModelRegistryEntry(
                    model_version=MODEL_VERSION,
                    model_family="lightgbm_match_winner",
                    experiment_run_id="run-1",
                    registered_at=BASE - timedelta(days=1),
                    artifact_uri="file:///models/run-1.txt",
                )
            ),
            tracker=StubTracker(
                ExperimentRun(
                    run_id="run-1",
                    model_family="lightgbm_match_winner",
                    started_at=BASE - timedelta(days=2),
                    finished_at=BASE - timedelta(days=2) + timedelta(minutes=5),
                    status=ExperimentStatus.COMPLETED,
                    dataset_version_id="gold-2026-02-28",
                    feature_set_version="v1",
                    config={"num_leaves": 63},
                    random_seed=42,
                    metrics={"brier_score": 0.19},
                )
            ),
            policy=FractionalKelly(fraction=0.25),
            gate=RiskGate(
                rules=(FixtureCorrelationLimit(limit=RiskLimit(max_fixture_exposure_fraction=0.5)),)
            ),
            bankroll=Decimal("1000"),
        )
        self.state = TerminalState(
            bus=self.bus,
            initial_bankroll=Decimal("1000"),
            staking_policy=FractionalKelly(fraction=0.25),
            loop=self.loop,
            mc_simulations=50,
            mc_seed=11,
        )
        self.app = DashboardApp(bus=self.bus, state=self.state)


@pytest.fixture
def wiring() -> Wiring:
    return Wiring()


def _run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


class TestDashboardDrivenByRealReplay:
    """Every case runs its `async with app.run_test()` body inside
    `asyncio.run`, the same pattern `tests/unit/terminal/test_app.py` uses
    -- no `pytest-asyncio`, nothing beyond the stdlib, matching
    `pyproject.toml`'s own minimal-dependency discipline."""

    def test_replay_populates_every_data_bearing_panel(self, wiring: Wiring) -> None:
        async def scenario() -> None:
            wiring.loop.watch(_predictions(), bookmaker=BOOKMAKER)
            wiring.loop.start()

            async with wiring.app.run_test() as pilot:
                ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(wiring.bus)
                await pilot.pause(0.1)

                fixtures_table = wiring.app.query_one(FixturesPanel).query_one(DataTable)
                assert fixtures_table.row_count > 0

                recommendation_table = wiring.app.query_one(RecommendationPanel).query_one(
                    DataTable
                )
                assert recommendation_table.row_count > 0

                portfolio_body = str(
                    wiring.app.query_one(PortfolioPanel)
                    .query_one("#portfolio-body", Static)
                    .renderable
                )
                assert "no settlement feed" in portfolio_body

                log_entries = wiring.state.activity_log()
                assert {"recommendation"} <= {entry.kind for entry in log_entries}

        _run(scenario())

    def test_recommendations_carry_full_lineage_back_to_the_registry(self, wiring: Wiring) -> None:
        async def scenario() -> None:
            wiring.loop.watch(_predictions(), bookmaker=BOOKMAKER)
            wiring.loop.start()

            async with wiring.app.run_test() as pilot:
                ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(wiring.bus)
                await pilot.pause(0.1)

                (update,) = wiring.state.recommendations()[-1:]
                assert update.lineage.model_version == MODEL_VERSION
                assert update.lineage.experiment_run_id == "run-1"
                assert update.lineage.dataset_version_id == "gold-2026-02-28"

        _run(scenario())

    def test_system_health_reflects_the_real_bus_traffic(self, wiring: Wiring) -> None:
        async def scenario() -> None:
            wiring.loop.watch(_predictions(), bookmaker=BOOKMAKER)
            wiring.loop.start()

            async with wiring.app.run_test() as pilot:
                ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(wiring.bus)
                await pilot.pause(0.1)

                health = wiring.state.system_health()
                assert health.total_events == wiring.bus.sequence
                assert health.provider_status == "streaming"
                assert health.dropped_events == 0

        _run(scenario())

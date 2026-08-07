"""Run the live trading dashboard against a deterministic replay feed.

`python -m soccer_quant.terminal`

Demo wiring only -- the registry and tracker below are in-memory stand-ins
for a database, the same role `StubRegistry`/`StubTracker` play in
`tests/integration/pipelines/test_live_loop_integration.py`, whose
`Wiring` class this mirrors. No model, prediction, or price here is real;
they exist only to drive every panel with something to show. Swapping in a
real `ModelRegistry`, `ExperimentTracker`, and a real
`StreamingDataProvider` changes none of `DashboardApp`, `TerminalState`,
or `LiveTradingLoop` -- this module is the only thing that is demo-shaped.

`ReplayOddsProvider.publish_to` runs on its own thread so that `App.run()`
can own the main thread's asyncio loop, exactly the topology a real feed
has (ADR-0012, ADR-0013): odds arrive from elsewhere, the dashboard never
polls for them.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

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
from soccer_quant.streaming.events import EventBus, StreamEvent, Topic
from soccer_quant.terminal.app import DashboardApp
from soccer_quant.terminal.state import TerminalState

_BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
_MODEL_VERSION = "demo_match_winner-run-1"
_BOOKMAKER = "DemoBook"
_FIXTURE = derive_canonical_id(EntityType.FIXTURE, "demo-1")

_MOVEMENT: tuple[dict[str, str], ...] = (
    {"home": "1.70", "draw": "3.80", "away": "6.50"},
    {"home": "1.85", "draw": "3.70", "away": "5.80"},
    {"home": "1.90", "draw": "3.70", "away": "5.50"},
    {"home": "2.05", "draw": "3.60", "away": "4.80"},
    {"home": "2.20", "draw": "3.60", "away": "4.20"},
    {"home": "2.10", "draw": "3.65", "away": "4.40"},
)


class _DemoRegistry:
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

    def latest(self, model_family: str) -> ModelRegistryEntry | None:  # noqa: ARG002
        return self._entry


class _DemoTracker:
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

    def iter_runs(
        self,
        *,
        model_family: str | None = None,  # noqa: ARG002
    ) -> Iterator[ExperimentRun]:
        yield self._run


def _quote(selection: MatchWinnerSelection, price: str, minute: int) -> OddsQuote:
    at = _BASE + timedelta(minutes=minute)
    return OddsQuote(
        fixture_id=_FIXTURE,
        bookmaker=_BOOKMAKER,
        runner=MatchWinnerRunner(selection=selection),
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=at,
        ingested_at=at,
        sources=(
            SourceRef(
                provider_id="demo",
                provider_native_id=f"{selection.value}-{minute}",
                retrieved_at=at,
            ),
        ),
    )


def _history() -> list[OddsQuote]:
    quotes: list[OddsQuote] = []
    for minute, prices in enumerate(_MOVEMENT):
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
            fixture_id=_FIXTURE,
            runner=MatchWinnerRunner(selection=selection),
            model_version=_MODEL_VERSION,
            prediction_timestamp=_BASE,
            predicted_probability=probability,
            confidence=0.75,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )
        for selection, probability in probabilities.items()
    )


def _build(*, speed: PlaybackSpeed = PlaybackSpeed.FIVE) -> tuple[DashboardApp, threading.Thread]:
    """Wire bus, loop, state, app, and feed thread -- everything short of
    actually running the terminal. Separated from `main()` so the wiring
    itself is unit-testable without launching a real `Textual` screen.
    """
    bus = EventBus()
    book = LiveOddsBook()

    loop = LiveTradingLoop(
        bus=bus,
        book=book,
        registry=_DemoRegistry(
            ModelRegistryEntry(
                model_version=_MODEL_VERSION,
                model_family="demo_match_winner",
                experiment_run_id="run-1",
                registered_at=_BASE - timedelta(days=1),
                artifact_uri="file:///models/run-1.txt",
            )
        ),
        tracker=_DemoTracker(
            ExperimentRun(
                run_id="run-1",
                model_family="demo_match_winner",
                started_at=_BASE - timedelta(days=2),
                finished_at=_BASE - timedelta(days=2) + timedelta(minutes=5),
                status=ExperimentStatus.COMPLETED,
                dataset_version_id="gold-2026-02-28",
                feature_set_version="v1",
                config={},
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
    loop.watch(_predictions(), bookmaker=_BOOKMAKER)
    loop.start()

    state = TerminalState(
        bus=bus,
        initial_bankroll=Decimal("1000"),
        staking_policy=FractionalKelly(fraction=0.25),
        loop=loop,
    )

    def _sync_positions(event: StreamEvent) -> None:
        """Feed the dashboard's own read of "what is currently open" back
        into the risk gate's view of existing exposure.

        `LiveTradingLoop.update_positions` exists precisely for this, and
        nothing upstream of commit 4 calls it -- confirmed by running
        this dashboard against a real replay (M14 commit 4's own manual
        QA pass): without it, `FixtureCorrelationLimit` evaluates every
        proposed order against an empty position list, so cumulative
        exposure across many approved recommendations is never actually
        capped, no matter how tight the configured limit. Subscribed
        after `state` (bus delivery is in subscription order), so
        `state.portfolio()` already reflects the order this same
        recommendation just added before the gate sees it on the next
        one.
        """
        if event.topic == Topic.RECOMMENDATION:
            loop.update_positions(state.portfolio().positions)

    bus.subscribe(_sync_positions, topics=[Topic.RECOMMENDATION])

    app = DashboardApp(bus=bus, state=state)

    provider = ReplayOddsProvider(_history(), speed=speed)
    feed_thread = threading.Thread(target=provider.publish_to, args=(bus,), daemon=True)
    feed_thread.start()

    return app, feed_thread


def main() -> None:  # pragma: no cover - launches a real interactive terminal
    app, _feed_thread = _build()
    app.run()


if __name__ == "__main__":
    main()

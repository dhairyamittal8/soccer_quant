"""Tests for soccer_quant.terminal.__main__'s wiring.

`main()` itself launches a real, blocking interactive terminal and is
excluded from coverage for exactly that reason (its own `# pragma: no
cover` comment). Everything it depends on -- the demo fixtures, the
in-memory registry/tracker stand-ins, and `_build`'s wiring of
`EventBus`/`LiveTradingLoop`/`TerminalState`/`DashboardApp` -- is real
code this module owns and is tested here like any other.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.registry.ports import ModelRegistryEntry
from soccer_quant.streaming.clock import PlaybackSpeed
from soccer_quant.terminal.__main__ import (
    _BOOKMAKER,
    _MODEL_VERSION,
    _build,
    _DemoRegistry,
    _DemoTracker,
    _history,
    _predictions,
    _quote,
)
from soccer_quant.terminal.app import DashboardApp


class TestDemoFixtures:
    def test_history_covers_every_selection_at_every_tick(self) -> None:
        history = _history()
        assert len(history) == 3 * 6  # 3 selections x 6 movement ticks
        assert {quote.bookmaker for quote in history} == {_BOOKMAKER}

    def test_predictions_are_one_coherent_match_winner_book(self) -> None:
        predictions = _predictions()
        assert len(predictions) == 3
        assert {p.model_version for p in predictions} == {_MODEL_VERSION}
        assert sum(p.predicted_probability for p in predictions) == 1.0

    def test_quote_carries_the_requested_price_and_selection(self) -> None:
        quote = _quote(MatchWinnerSelection.HOME, "1.80", 2)
        assert quote.price == Decimal("1.80")
        assert quote.runner.selection == MatchWinnerSelection.HOME


class TestDemoRegistryAndTracker:
    def test_registry_resolves_the_registered_model_version(self) -> None:
        entry = ModelRegistryEntry(
            model_version="v1",
            model_family="fam",
            experiment_run_id="run-1",
            registered_at=datetime(2026, 1, 1, tzinfo=UTC),
            artifact_uri="file:///m.txt",
        )
        registry = _DemoRegistry(entry)
        assert registry.require("v1") is entry
        assert registry.get("missing") is None
        assert registry.latest("fam") is entry

    def test_tracker_resolves_the_recorded_run(self) -> None:
        run = ExperimentRun(
            run_id="run-1",
            model_family="fam",
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            finished_at=datetime(2026, 1, 1, tzinfo=UTC),
            status=ExperimentStatus.COMPLETED,
            dataset_version_id="gold-1",
            feature_set_version="v1",
            config={},
            random_seed=1,
            metrics={},
        )
        tracker = _DemoTracker(run)
        assert tracker.require("run-1") is run
        assert tracker.get("missing") is None
        assert list(tracker.iter_runs()) == [run]


class TestBuild:
    def test_build_wires_a_running_loop_and_feeds_it_to_completion(self) -> None:
        app, feed_thread = _build(speed=PlaybackSpeed.MAX)
        try:
            feed_thread.join(timeout=10)
            assert not feed_thread.is_alive()
            assert isinstance(app, DashboardApp)
            fixtures = app._state.fixtures()
            assert fixtures, "the demo replay produced no odds at all"
        finally:
            app._state.stop()

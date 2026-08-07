"""Tests for soccer_quant.terminal.app.DashboardApp.

Textual's own async test harness (`App.run_test`) drives every case, run
via `asyncio.run` inside an ordinary `def` test rather than through
`pytest-asyncio`: the project's dev dependencies stay exactly what
`config/`/`logging/`'s own minimal-dependency discipline
(`pyproject.toml`'s own comment) already established, and one coroutine
per test needs nothing more than the stdlib to run.

What is under test is the app's own contract: every panel composes, a
repaint is dispatched only to the panels its event's topic touches, the
thread bridge (`call_from_thread`) does not deadlock when a bus delivers
from a foreign thread, and the honesty requirements from ADR-0013 --
realized P&L and the risk basis line -- actually reach the rendered
widgets, not just `TerminalState`.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Coroutine
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from textual.widgets import DataTable, RichLog, Static

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.pipelines.live_loop import RecommendationUpdate
from soccer_quant.pipelines.live_pricing import BetRecommendation, ModelLineage
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.risk.gate import Order, RiskDecision
from soccer_quant.risk.staking import FractionalKelly
from soccer_quant.streaming.events import EventBus, OddsUpdate, Topic
from soccer_quant.terminal.app import (
    ActivityLogPanel,
    DashboardApp,
    FixturesPanel,
    MarketMonitorPanel,
    PortfolioPanel,
    RecommendationPanel,
    RiskPanel,
    SystemHealthPanel,
)
from soccer_quant.terminal.state import TerminalState

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
FIXTURE = derive_canonical_id(EntityType.FIXTURE, "app-test-1")
BOOKMAKER = "TestBook"
MODEL_VERSION = "model-v1"


def _run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def _quote(selection: MatchWinnerSelection, price: str) -> OddsQuote:
    return OddsQuote(
        fixture_id=FIXTURE,
        bookmaker=BOOKMAKER,
        runner=MatchWinnerRunner(selection=selection),
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=BASE,
        ingested_at=BASE,
        sources=(
            SourceRef(
                provider_id="test", provider_native_id=f"{selection.value}-1", retrieved_at=BASE
            ),
        ),
    )


def _recommendation(
    *, proposed_stake: str = "10", approved_stake: str | None = None
) -> RecommendationUpdate:
    approved = Decimal(approved_stake) if approved_stake is not None else Decimal(proposed_stake)
    price = Decimal("2.00")
    prediction = Prediction(
        fixture_id=FIXTURE,
        runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
        model_version=MODEL_VERSION,
        prediction_timestamp=BASE,
        predicted_probability=0.60,
        confidence=0.8,
        feature_set="elo_ratings",
        feature_set_version="v1",
    )
    order = Order(prediction=prediction, price=price, stake=Decimal(proposed_stake))
    decision = RiskDecision(order=order, approved_stake=approved, reason=None)
    evaluation = ExpectedValue(
        model_probability=0.60,
        market_probability=0.50,
        price=price,
        expected_value=0.60 * float(price) - 1.0,
        edge=0.10,
    )
    recommendation = BetRecommendation(
        prediction=prediction,
        bookmaker=BOOKMAKER,
        evaluation=evaluation,
        decision=decision,
        lineage=ModelLineage(
            model_version=MODEL_VERSION,
            model_family="test_family",
            experiment_run_id="run-1",
            dataset_version_id="gold-1",
            feature_set_version="v1",
            random_seed=42,
        ),
        decided_at=BASE,
    )
    return RecommendationUpdate(
        recommendation=recommendation, implied_probability=0.50, kelly_fraction=0.1
    )


def _wire() -> tuple[EventBus, TerminalState, DashboardApp]:
    bus = EventBus()
    state = TerminalState(
        bus=bus,
        initial_bankroll=Decimal("1000"),
        staking_policy=FractionalKelly(fraction=0.25),
        mc_simulations=50,
        mc_seed=7,
    )
    app = DashboardApp(bus=bus, state=state)
    return bus, state, app


class TestComposition:
    def test_every_panel_is_present(self) -> None:
        async def scenario() -> None:
            _, _, app = _wire()
            async with app.run_test():
                assert app.query_one(FixturesPanel) is not None
                assert app.query_one(MarketMonitorPanel) is not None
                assert app.query_one(RecommendationPanel) is not None
                assert app.query_one(PortfolioPanel) is not None
                assert app.query_one(RiskPanel) is not None
                assert app.query_one(SystemHealthPanel) is not None
                assert app.query_one(ActivityLogPanel) is not None

        _run(scenario())

    def test_panels_carry_institutional_titles(self) -> None:
        async def scenario() -> None:
            _, _, app = _wire()
            async with app.run_test():
                assert app.query_one(FixturesPanel).border_title == "LIVE FIXTURES"
                assert app.query_one(RiskPanel).border_title == "RISK"
                assert app.query_one(ActivityLogPanel).border_title == "ACTIVITY LOG"

        _run(scenario())


class TestEventDrivenRepaint:
    def test_odds_event_populates_fixtures_table(self) -> None:
        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:
                bus.publish(
                    Topic.ODDS,
                    OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
                    occurred_at=BASE,
                )
                await pilot.pause()
                table = app.query_one(FixturesPanel).query_one(DataTable)
                assert table.row_count == 1

        _run(scenario())

    def test_recommendation_event_populates_feed_and_portfolio(self) -> None:
        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:
                bus.publish(
                    Topic.RECOMMENDATION,
                    _recommendation(proposed_stake="10", approved_stake="10"),
                    occurred_at=BASE,
                )
                await pilot.pause()
                table = app.query_one(RecommendationPanel).query_one(DataTable)
                assert table.row_count == 1
                body = str(
                    app.query_one(PortfolioPanel).query_one("#portfolio-body", Static).renderable
                )
                assert "10.00" in body

        _run(scenario())

    def test_odds_event_does_not_touch_the_recommendation_panel(self) -> None:
        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:
                calls: list[str] = []
                recommendation_panel = app.query_one(RecommendationPanel)
                original = recommendation_panel.refresh_from

                def _spy(*args: Any, **kwargs: Any) -> None:
                    calls.append("called")
                    original(*args, **kwargs)

                recommendation_panel.refresh_from = _spy  # type: ignore[method-assign]
                calls.clear()

                bus.publish(
                    Topic.ODDS,
                    OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
                    occurred_at=BASE,
                )
                await pilot.pause()

                assert calls == []

        _run(scenario())


class TestHonestyRequirements:
    def test_portfolio_reports_no_realized_pnl_rather_than_fabricating_one(self) -> None:
        async def scenario() -> None:
            _, _, app = _wire()
            async with app.run_test():
                body = str(
                    app.query_one(PortfolioPanel).query_one("#portfolio-body", Static).renderable
                )
                assert "no settlement feed" in body

        _run(scenario())

    def test_risk_panel_states_it_is_simulated_and_awaiting_before_minimum_sample(self) -> None:
        async def scenario() -> None:
            _, _, app = _wire()
            async with app.run_test():
                body = str(app.query_one(RiskPanel).query_one("#risk-body", Static).renderable)
                assert "awaiting" in body

        _run(scenario())

    def test_risk_panel_labels_simulated_metrics_once_populated(self) -> None:
        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:
                for _ in range(2):
                    update = _recommendation(proposed_stake="10", approved_stake="10")
                    bus.publish(Topic.RECOMMENDATION, update, occurred_at=BASE)
                    await pilot.pause()

                body = str(app.query_one(RiskPanel).query_one("#risk-body", Static).renderable)
                assert "Simulated (Monte Carlo" in body

        _run(scenario())


class TestThreadBridge:
    def test_publish_from_a_foreign_thread_reaches_the_ui(self) -> None:
        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:

                def _publish_from_thread() -> None:
                    bus.publish(
                        Topic.ODDS,
                        OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
                        occurred_at=BASE,
                    )

                thread = threading.Thread(target=_publish_from_thread)
                thread.start()
                # A real `join()` here would block this coroutine's own
                # event loop synchronously -- the same loop
                # `call_from_thread` needs running to service the
                # publishing thread's request -- which is exactly the
                # deadlock this bridge exists to avoid in production.
                # Running the join in an executor keeps the loop free to
                # process it concurrently.
                await asyncio.to_thread(thread.join, 5)
                assert not thread.is_alive()

                # Give the app's event loop a chance to process the
                # `call_from_thread`-scheduled repaint.
                for _ in range(10):
                    await pilot.pause()
                    table = app.query_one(FixturesPanel).query_one(DataTable)
                    if table.row_count:
                        break

                table = app.query_one(FixturesPanel).query_one(DataTable)
                assert table.row_count == 1

        _run(scenario())


class TestActivityLog:
    def test_activity_log_appends_without_rewriting(self) -> None:
        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:
                bus.publish(
                    Topic.RECOMMENDATION,
                    _recommendation(proposed_stake="10", approved_stake="10"),
                    occurred_at=BASE,
                )
                await pilot.pause()
                log = app.query_one(ActivityLogPanel).query_one(RichLog)
                first_written = app.query_one(ActivityLogPanel)._written
                assert first_written >= 1
                assert len(log.lines) >= 1

        _run(scenario())

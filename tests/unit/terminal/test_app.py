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

from rich.text import Text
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
    _GAUGE_BAD,
    _GAUGE_GOOD,
    _GAUGE_WARN,
    _GAUGE_WIDTH,
    _SPARK_BLOCKS,
    _SPARKLINE_WIDTH,
    ActivityLogPanel,
    DashboardApp,
    FixturesPanel,
    MarketMonitorPanel,
    OpportunitiesPanel,
    PortfolioPanel,
    RecommendationPanel,
    RiskPanel,
    SystemHealthPanel,
    _gauge_bar,
    _intensity_bar,
    _sparkline,
)
from soccer_quant.terminal.state import RiskSnapshot, TerminalState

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
    *,
    proposed_stake: str = "10",
    approved_stake: str | None = None,
    selection: MatchWinnerSelection = MatchWinnerSelection.HOME,
    price: str = "2.00",
    model_probability: float = 0.60,
) -> RecommendationUpdate:
    approved = Decimal(approved_stake) if approved_stake is not None else Decimal(proposed_stake)
    decimal_price = Decimal(price)
    prediction = Prediction(
        fixture_id=FIXTURE,
        runner=MatchWinnerRunner(selection=selection),
        model_version=MODEL_VERSION,
        prediction_timestamp=BASE,
        predicted_probability=model_probability,
        confidence=0.8,
        feature_set="elo_ratings",
        feature_set_version="v1",
    )
    order = Order(prediction=prediction, price=decimal_price, stake=Decimal(proposed_stake))
    decision = RiskDecision(order=order, approved_stake=approved, reason=None)
    market_probability = 1.0 / float(decimal_price)
    evaluation = ExpectedValue(
        model_probability=model_probability,
        market_probability=market_probability,
        price=decimal_price,
        expected_value=model_probability * float(decimal_price) - 1.0,
        edge=model_probability - market_probability,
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
        recommendation=recommendation, implied_probability=market_probability, kelly_fraction=0.1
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


class TestGaugeBar:
    """`_gauge_bar`: the threshold-colored bar `RiskPanel`'s gauges read
    (Commit 5). Tested directly as a pure function."""

    def test_good_value_is_green(self) -> None:
        _, style = _gauge_bar(
            0.01, warn=0.05, bad=0.20, higher_is_worse=True, bar_lo=0.0, bar_hi=0.30
        )
        assert style == _GAUGE_GOOD

    def test_warn_band_is_yellow(self) -> None:
        _, style = _gauge_bar(
            0.10, warn=0.05, bad=0.20, higher_is_worse=True, bar_lo=0.0, bar_hi=0.30
        )
        assert style == _GAUGE_WARN

    def test_bad_value_is_red(self) -> None:
        _, style = _gauge_bar(
            0.25, warn=0.05, bad=0.20, higher_is_worse=True, bar_lo=0.0, bar_hi=0.30
        )
        assert style == _GAUGE_BAD

    def test_higher_is_better_flips_the_bands(self) -> None:
        # Sharpe-shaped: >=1.0 good, [0, 1.0) warn, <0 bad.
        _, high_style = _gauge_bar(
            1.5, warn=1.0, bad=0.0, higher_is_worse=False, bar_lo=-1.0, bar_hi=2.0
        )
        _, low_style = _gauge_bar(
            -0.5, warn=1.0, bad=0.0, higher_is_worse=False, bar_lo=-1.0, bar_hi=2.0
        )
        assert high_style == _GAUGE_GOOD
        assert low_style == _GAUGE_BAD

    def test_bar_clamps_beyond_its_display_range(self) -> None:
        bar, _ = _gauge_bar(
            999.0, warn=0.05, bad=0.20, higher_is_worse=True, bar_lo=0.0, bar_hi=0.30
        )
        assert bar == "█" * _GAUGE_WIDTH

        bar, _ = _gauge_bar(
            -999.0, warn=0.05, bad=0.20, higher_is_worse=True, bar_lo=0.0, bar_hi=0.30
        )
        assert bar == "░" * _GAUGE_WIDTH


class TestIntensityBar:
    """`_intensity_bar`: the neutral (uncolored) magnitude bar System
    Health's throughput line reads (Commit 5)."""

    def test_scales_with_value(self) -> None:
        empty = _intensity_bar(0.0, hi=50.0)
        half = _intensity_bar(25.0, hi=50.0)
        full = _intensity_bar(50.0, hi=50.0)
        assert empty == "░" * _GAUGE_WIDTH
        assert full == "█" * _GAUGE_WIDTH
        assert 0 < half.count("█") < _GAUGE_WIDTH

    def test_clamps_beyond_hi(self) -> None:
        assert _intensity_bar(999.0, hi=50.0) == "█" * _GAUGE_WIDTH


class TestSparkline:
    """`_sparkline`: the pure block-character rendering `FixturesPanel`'s
    Trend column reads (Commit 4). Tested directly as a pure function,
    matching this codebase's own precedent
    (`tests/unit/models/test_elo_baseline.py`'s `_category_probabilities`)."""

    def test_fewer_than_two_points_is_empty(self) -> None:
        assert _sparkline([]) == ""
        assert _sparkline([Decimal("1.80")]) == ""

    def test_a_flat_series_is_the_lowest_block_throughout(self) -> None:
        assert (
            _sparkline([Decimal("2.00"), Decimal("2.00"), Decimal("2.00")]) == _SPARK_BLOCKS[0] * 3
        )

    def test_an_ascending_series_ends_on_the_highest_block(self) -> None:
        result = _sparkline([Decimal("1.00"), Decimal("2.00"), Decimal("3.00")])
        assert result[0] == _SPARK_BLOCKS[0]
        assert result[-1] == _SPARK_BLOCKS[-1]
        assert len(result) == 3

    def test_only_the_most_recent_window_is_rendered(self) -> None:
        result = _sparkline([Decimal(i) for i in range(_SPARKLINE_WIDTH + 20)])
        assert len(result) == _SPARKLINE_WIDTH


class TestComposition:
    def test_every_panel_is_present(self) -> None:
        async def scenario() -> None:
            _, _, app = _wire()
            async with app.run_test():
                assert app.query_one(OpportunitiesPanel) is not None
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
                assert app.query_one(OpportunitiesPanel).border_title == "TOP OPPORTUNITIES"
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
                await pilot.pause(0.1)
                table = app.query_one(FixturesPanel).query_one(DataTable)
                assert table.row_count == 1

        _run(scenario())

    def test_repeat_odds_updates_the_existing_row_rather_than_adding_one(self) -> None:
        """A second arrival for the same runner must go through
        `DataTable.update_cell`, not `add_row` -- the incremental-update
        path this panel exists for (ADR-0013: "no unnecessary
        rerenders")."""

        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:
                bus.publish(
                    Topic.ODDS,
                    OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
                    occurred_at=BASE,
                )
                await pilot.pause(0.1)
                bus.publish(
                    Topic.ODDS,
                    OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "2.10")),
                    occurred_at=BASE,
                )
                await pilot.pause(0.1)

                table = app.query_one(FixturesPanel).query_one(DataTable)
                assert table.row_count == 1
                row = table.get_row_at(0)
                assert "2.10" in str(row[4])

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
                await pilot.pause(0.1)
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
                await pilot.pause(0.1)

                assert calls == []

        _run(scenario())


class TestTopOpportunities:
    """`OpportunitiesPanel`: ranked by expected value descending, and the
    "just changed" flash (`_FLASH`) that fades after exactly one repaint
    (Commit 3)."""

    def test_ranked_by_expected_value_descending(self) -> None:
        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:
                # HOME: EV = 0.60 * 2.00 - 1 = 0.20.
                bus.publish(
                    Topic.RECOMMENDATION,
                    _recommendation(selection=MatchWinnerSelection.HOME, price="2.00"),
                    occurred_at=BASE,
                )
                # DRAW: EV = 0.50 * 3.00 - 1 = 0.50 -- ranks above HOME.
                bus.publish(
                    Topic.RECOMMENDATION,
                    _recommendation(
                        selection=MatchWinnerSelection.DRAW,
                        price="3.00",
                        model_probability=0.50,
                    ),
                    occurred_at=BASE,
                )
                await pilot.pause(0.1)

                table = app.query_one(OpportunitiesPanel).query_one(DataTable)
                assert table.row_count == 2
                assert "draw" in str(table.get_row_at(0)[4]).lower()
                assert "home" in str(table.get_row_at(1)[4]).lower()

        _run(scenario())

    def test_a_new_ev_flashes_then_settles_on_the_next_repaint(self) -> None:
        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:
                table = app.query_one(OpportunitiesPanel).query_one(DataTable)

                bus.publish(Topic.RECOMMENDATION, _recommendation(), occurred_at=BASE)
                await pilot.pause(0.1)
                assert table.get_row_at(0)[5].style == "bold yellow"

                # A second recommendation with the *same* EV: the table
                # still rebuilds (ranking could change), but this cell's
                # value did not, so the flash must not still be showing.
                bus.publish(Topic.RECOMMENDATION, _recommendation(), occurred_at=BASE)
                await pilot.pause(0.1)
                assert table.get_row_at(0)[5].style != "bold yellow"

        _run(scenario())


class TestFlashOnChange:
    """`FixturesPanel`'s price-cell flash: on for exactly the repaint right
    after a change, gone by the next one if the price held (Commit 3)."""

    def test_a_price_change_flashes_then_settles(self) -> None:
        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:
                table = app.query_one(FixturesPanel).query_one(DataTable)

                bus.publish(
                    Topic.ODDS,
                    OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
                    occurred_at=BASE,
                )
                await pilot.pause(0.1)
                assert table.get_row_at(0)[4].style == "bold yellow"

                # Same price republished (the common case at high tick
                # rates, `pipelines.live_loop`'s own reasoning): the cell
                # must return to its normal style on this next repaint.
                bus.publish(
                    Topic.ODDS,
                    OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
                    occurred_at=BASE,
                )
                await pilot.pause(0.1)
                assert table.get_row_at(0)[4].style != "bold yellow"

                # A genuine move flashes again.
                bus.publish(
                    Topic.ODDS,
                    OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.90")),
                    occurred_at=BASE,
                )
                await pilot.pause(0.1)
                assert table.get_row_at(0)[4].style == "bold yellow"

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
            bus, state, app = _wire()
            async with app.run_test() as pilot:
                for _ in range(2):
                    update = _recommendation(proposed_stake="10", approved_stake="10")
                    bus.publish(Topic.RECOMMENDATION, update, occurred_at=BASE)
                    await pilot.pause(0.1)

                # The Monte Carlo recompute runs on its own thread
                # (never the publishing one -- M14 commit 4's own manual
                # QA pass found the synchronous version throttling the
                # feed under load), so the panel reflects it only once
                # both the computation has landed and a further event
                # triggers the next repaint.
                future = state._risk_future
                assert future is not None
                await asyncio.to_thread(future.result, 5)
                bus.publish(
                    Topic.RECOMMENDATION,
                    _recommendation(proposed_stake="10", approved_stake="10"),
                    occurred_at=BASE,
                )
                await pilot.pause(0.1)

                body = str(app.query_one(RiskPanel).query_one("#risk-body", Static).renderable)
                assert "Simulated (Monte Carlo" in body

        _run(scenario())

    def test_risk_panel_formats_infinite_and_nan_metrics_without_pythons_own_spelling(
        self,
    ) -> None:
        """Regression test for a real bug found running this dashboard
        against a real replay (M14 commit 4's own manual QA pass):
        `risk.metrics.sortino_ratio` legitimately returns `float("inf")`
        when the simulated paths have zero downside deviation, and the
        panel rendered Python's own `"inf"` verbatim until this fix."""

        async def scenario() -> None:
            _, _, app = _wire()
            async with app.run_test():
                snapshot = RiskSnapshot(
                    basis="Simulated (Monte Carlo, 10 paths x 5 opportunities)",
                    risk_of_ruin=0.0,
                    sharpe_ratio=float("nan"),
                    sortino_ratio=float("inf"),
                    expected_max_drawdown=0.1,
                    value_at_risk=float("-inf"),
                    conditional_value_at_risk=-0.05,
                    approved_count=1,
                    shrunk_count=0,
                    vetoed_count=0,
                    last_gate_reason=None,
                )
                app.query_one(RiskPanel).refresh_from(snapshot)
                body = str(app.query_one(RiskPanel).query_one("#risk-body", Static).renderable)

                assert "inf" not in body.lower()
                assert "n/a" in body.lower()
                assert "∞" in body

        _run(scenario())


class TestRiskGauges:
    """`RiskPanel`'s threshold-colored gauges (Commit 5): the rendered
    `Text`'s own style spans, not just its plain content, since color band
    is the thing under test here."""

    @staticmethod
    def _snapshot(**overrides: object) -> RiskSnapshot:
        base: dict[str, object] = {
            "basis": "Simulated (Monte Carlo, 500 paths x 10 opportunities)",
            "risk_of_ruin": 0.01,
            "sharpe_ratio": 1.5,
            "sortino_ratio": 1.5,
            "expected_max_drawdown": 0.05,
            "value_at_risk": 0.05,
            "conditional_value_at_risk": 0.05,
            "approved_count": 1,
            "shrunk_count": 0,
            "vetoed_count": 0,
            "last_gate_reason": None,
        }
        base.update(overrides)
        return RiskSnapshot(**base)  # type: ignore[arg-type]

    def test_a_high_risk_of_ruin_renders_the_bad_gauge_style(self) -> None:
        async def scenario() -> None:
            _, _, app = _wire()
            async with app.run_test():
                app.query_one(RiskPanel).refresh_from(self._snapshot(risk_of_ruin=0.90))
                body = app.query_one(RiskPanel).query_one("#risk-body", Static).renderable
                assert isinstance(body, Text)
                styles = {span.style for span in body.spans}
                assert _GAUGE_BAD in styles

        _run(scenario())

    def test_a_low_risk_of_ruin_renders_the_good_gauge_style(self) -> None:
        async def scenario() -> None:
            _, _, app = _wire()
            async with app.run_test():
                app.query_one(RiskPanel).refresh_from(self._snapshot(risk_of_ruin=0.001))
                body = app.query_one(RiskPanel).query_one("#risk-body", Static).renderable
                assert isinstance(body, Text)
                styles = {span.style for span in body.spans}
                assert _GAUGE_GOOD in styles
                assert _GAUGE_BAD not in styles

        _run(scenario())

    def test_a_missing_metric_renders_no_gauge_for_that_line(self) -> None:
        async def scenario() -> None:
            _, _, app = _wire()
            async with app.run_test():
                app.query_one(RiskPanel).refresh_from(self._snapshot(risk_of_ruin=None))
                body = str(app.query_one(RiskPanel).query_one("#risk-body", Static).renderable)
                assert f"{'Risk of Ruin:':<15}—" in body

        _run(scenario())


class TestAvailableBankrollTrend:
    """`PortfolioPanel`'s available-bankroll sparkline (Commit 5)."""

    def test_appears_after_two_approved_orders(self) -> None:
        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:
                for _ in range(2):
                    bus.publish(
                        Topic.RECOMMENDATION,
                        _recommendation(proposed_stake="10", approved_stake="10"),
                        occurred_at=BASE,
                    )
                    await pilot.pause(0.1)

                body = str(
                    app.query_one(PortfolioPanel).query_one("#portfolio-body", Static).renderable
                )
                assert any(block in body for block in _SPARK_BLOCKS)

        _run(scenario())

    def test_absent_with_fewer_than_two_points(self) -> None:
        async def scenario() -> None:
            bus, _, app = _wire()
            async with app.run_test() as pilot:
                bus.publish(
                    Topic.RECOMMENDATION,
                    _recommendation(proposed_stake="10", approved_stake="10"),
                    occurred_at=BASE,
                )
                await pilot.pause(0.1)

                body = str(
                    app.query_one(PortfolioPanel).query_one("#portfolio-body", Static).renderable
                )
                assert not any(block in body for block in _SPARK_BLOCKS)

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
                    await pilot.pause(0.1)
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
                await pilot.pause(0.1)
                log = app.query_one(ActivityLogPanel).query_one(RichLog)
                first_written = app.query_one(ActivityLogPanel)._written
                assert first_written >= 1
                assert len(log.lines) >= 1

        _run(scenario())


class TestTeardownSafety:
    """Regression coverage for a real crash found running this dashboard
    against a real replay (M14 commit 4's own manual QA pass): the
    `_REPAINT_HZ` timer's own callback firing after a panel's child
    widgets were already torn down, raising `NoMatches` and taking the
    whole app down with it. `on_unmount` stopping the timer narrows the
    window; it cannot close it, since a tick already scheduled before
    `stop()` runs is not retroactively cancelled -- which is exactly why
    `_flush_repaints` itself must survive a widget that is gone."""

    def test_flush_repaints_survives_a_panel_missing_its_child_widget(self) -> None:
        async def scenario() -> None:
            _bus, _, app = _wire()
            async with app.run_test():
                fixtures_panel = app.query_one(FixturesPanel)
                await fixtures_panel.query_one(DataTable).remove()

                app._dirty_topics.add(Topic.ODDS)
                # Must not raise -- this is the exact `NoMatches` the
                # real crash surfaced, reproduced directly rather than
                # by racing real teardown timing.
                app._flush_repaints()

        _run(scenario())

    def test_repaint_timer_and_bus_subscription_stop_on_unmount(self) -> None:
        async def scenario() -> None:
            _bus, _, app = _wire()
            async with app.run_test():
                timer = app._repaint_timer
                subscription = app._bus_subscription
                assert timer is not None
                assert subscription is not None

            # Outside the `async with`: the app has unmounted. `Timer.stop`
            # cancels its task and clears the reference; a live timer
            # never has `_task is None` while running.
            assert timer._task is None
            # A cancelled subscription is a no-op to unsubscribe again --
            # confirms `on_unmount` reached it without raising.
            subscription.cancel()

        _run(scenario())

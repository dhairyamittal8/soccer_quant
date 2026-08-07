"""The live trading dashboard's `Textual` application (M14 commit 4,
ADR-0013).

Every widget reads `TerminalState`, never the bus directly, and never on a
timer. This module owns exactly one bus subscription of its own -- for
`Topic.ODDS` and `Topic.RECOMMENDATION`, the same two topics `TerminalState`
subscribes to -- used purely to know *when* to repaint and which panels a
given event topic touches; `TerminalState`'s own subscription is what
mutates state, and it is constructed (and therefore subscribed) before this
app subscribes, so the bus's own "delivered in subscription order"
guarantee (`streaming/events.py`) means state is always current by the time
this app's handler reads it for the same event.

**Thread bridging, not polling.** A real feed publishes from its own
thread (`pipelines.live_loop`'s own docstring; ADR-0012). Textual owns an
asyncio loop on whichever thread started it. `on_mount` records that
thread's identity once; the bus handler compares against it on every event
and marshals through `call_from_thread` only when the publishing thread is
a different one. No `set_interval` timer drives any panel -- every repaint
is a direct consequence of an arriving event.

**Panels only repaint for the topics that touch them.** `Topic.ODDS`
repaints the fixtures/market-monitor/system-health panels;
`Topic.RECOMMENDATION` repaints the recommendation/portfolio/risk panels.
Both repaint the activity log and system health, since both can append to
either. A panel unrelated to an event's topic is never touched -- the
"no unnecessary rerenders" requirement, enforced by dispatch rather than by
hoping Textual's own diffing absorbs the waste.
"""

from __future__ import annotations

import threading
from typing import ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.widgets import DataTable, Digits, Footer, Header, RichLog, Static

from soccer_quant.pipelines.live_loop import RecommendationUpdate
from soccer_quant.streaming.events import EventBus, StreamEvent, Subscription, Topic
from soccer_quant.terminal.state import (
    ActivityEntry,
    FixtureBook,
    MarketTick,
    PortfolioSnapshot,
    RiskSnapshot,
    SystemHealthSnapshot,
    TerminalState,
)

_EV_POSITIVE = "bold green"
_EV_NEGATIVE = "bold red"
_MOVE_UP = "green"
_MOVE_DOWN = "red3"
_MUTED = "dim"

_ACTIVITY_STYLE: dict[str, str] = {
    "recommendation": "white",
    "stake_change": "cyan",
    "gate_rejection": "bold red",
    "odds_movement": "yellow",
    "model_update": "magenta",
}


def _ev_text(value: float) -> Text:
    return Text(f"{value:+.3f}", style=_EV_POSITIVE if value >= 0 else _EV_NEGATIVE)


class FixturesPanel(Vertical):
    """Live Fixtures: one row per fixture-market-bookmaker-selection, with
    the book's current price and a movement glyph. Updated incrementally,
    one row/cell at a time, since odds are this dashboard's highest-rate
    topic."""

    DEFAULT_CSS = """
    FixturesPanel { border: round $accent; padding: 0 1; }
    """

    _COLUMNS = ("Fixture", "Mkt", "Book", "Sel", "Price", "Move", "Ticks")

    def compose(self) -> ComposeResult:
        yield DataTable(id="fixtures-table", zebra_stripes=True, cursor_type="row")

    def on_mount(self) -> None:
        self.border_title = "LIVE FIXTURES"
        table = self.query_one(DataTable)
        self._columns = table.add_columns(*self._COLUMNS)

    def refresh_from(self, books: tuple[FixtureBook, ...]) -> None:
        table = self.query_one(DataTable)
        col = dict(zip(self._COLUMNS, self._columns, strict=True))
        for book in books:
            for runner, price in book.latest.items():
                key = (
                    f"{book.fixture_id}|{book.market.market_type.value}|"
                    f"{book.bookmaker}|{runner.selection}"
                )
                glyph = book.movement(runner)
                glyph_style = _MOVE_UP if glyph == "▲" else _MOVE_DOWN if glyph == "▼" else _MUTED
                if key in table.rows:
                    table.update_cell(key, col["Price"], f"{price:.2f}")
                    table.update_cell(key, col["Move"], Text(glyph, style=glyph_style))
                    table.update_cell(key, col["Ticks"], str(book.update_count))
                else:
                    table.add_row(
                        str(book.fixture_id)[-12:],
                        book.market.market_type.value,
                        book.bookmaker,
                        str(runner.selection),
                        f"{price:.2f}",
                        Text(glyph, style=glyph_style),
                        str(book.update_count),
                        key=key,
                    )


class MarketMonitorPanel(Vertical):
    """Every odds tick, most recent last, with changed prices highlighted
    and per-tick latency -- the raw feed, distinct from Live Fixtures'
    per-book summary."""

    DEFAULT_CSS = """
    MarketMonitorPanel { border: round $accent; padding: 0 1; }
    """

    _LIMIT = 40

    def compose(self) -> ComposeResult:
        yield DataTable(
            id="monitor-table", zebra_stripes=True, cursor_type="row", show_cursor=False
        )

    def on_mount(self) -> None:
        self.border_title = "MARKET MONITOR"
        table = self.query_one(DataTable)
        table.add_columns("Time", "Book", "Sel", "Price", "Δ", "Latency ms")

    def refresh_from(self, ticks: tuple[MarketTick, ...]) -> None:
        table = self.query_one(DataTable)
        table.clear()
        for tick in ticks[-self._LIMIT :]:
            price_style = "bold white" if tick.changed else _MUTED
            table.add_row(
                tick.observed_at.strftime("%H:%M:%S"),
                tick.bookmaker,
                str(tick.runner.selection),
                Text(f"{tick.price:.2f}", style=price_style),
                Text(
                    "CHANGED" if tick.changed else "·",
                    style="yellow" if tick.changed else _MUTED,
                ),
                f"{tick.latency_seconds * 1000:.1f}",
            )


class RecommendationPanel(Vertical):
    """The recommendation feed, newest first: BUY/SKIP, EV, Kelly %,
    stake, confidence, model version, and experiment lineage."""

    DEFAULT_CSS = """
    RecommendationPanel { border: round $accent; padding: 0 1; }
    """

    def compose(self) -> ComposeResult:
        yield DataTable(id="recommendation-table", zebra_stripes=True, cursor_type="row")

    def on_mount(self) -> None:
        self.border_title = "RECOMMENDATIONS"
        table = self.query_one(DataTable)
        table.add_columns(
            "Time",
            "Verdict",
            "Book",
            "Mkt",
            "Sel",
            "EV",
            "Kelly%",
            "Stake",
            "Conf",
            "Model",
            "Run",
            "Feat",
        )

    def refresh_from(self, updates: tuple[RecommendationUpdate, ...]) -> None:
        table = self.query_one(DataTable)
        table.clear()
        for update in updates:
            verdict = (
                Text("BUY", style="bold green")
                if update.is_actionable
                else Text("SKIP", style=_MUTED)
            )
            table.add_row(
                update.recommendation.decided_at.strftime("%H:%M:%S"),
                verdict,
                update.bookmaker,
                update.recommendation.prediction.runner.market.market_type.value,
                str(update.runner.selection),
                _ev_text(update.expected_value),
                f"{update.kelly_fraction * 100:.1f}",
                f"{update.stake:.2f}",
                f"{update.recommendation.prediction.confidence:.2f}",
                update.model_version,
                update.lineage.experiment_run_id,
                update.lineage.feature_set_version,
            )


class PortfolioPanel(Vertical):
    """Bankroll, exposure, open positions, and realized/unrealized P&L --
    the last two honestly reported as unavailable rather than fabricated
    (ADR-0013): nothing settles a live paper bet today."""

    DEFAULT_CSS = """
    PortfolioPanel { border: round $accent; padding: 0 1; }
    PortfolioPanel Digits { color: $success; }
    """

    def compose(self) -> ComposeResult:
        yield Digits("0.00", id="bankroll-digits")
        yield Static(id="portfolio-body")

    def on_mount(self) -> None:
        self.border_title = "PORTFOLIO"

    def refresh_from(self, snapshot: PortfolioSnapshot) -> None:
        self.query_one("#bankroll-digits", Digits).update(f"{snapshot.bankroll:.2f}")
        realized = "—" if snapshot.realized_pnl is None else f"{snapshot.realized_pnl:.2f}"
        unrealized = "—" if not snapshot.unrealized_pnl_available else "n/a"
        body = (
            f"Exposure:    {snapshot.exposure:.2f}\n"
            f"Available:   {snapshot.available_bankroll:.2f}\n"
            f"Positions:   {len(snapshot.positions)} "
            f"({snapshot.open_order_count} orders)\n"
            f"Realized:    {realized}  (no settlement feed)\n"
            f"Unrealized:  {unrealized}  (no mark-to-market feed)"
        )
        self.query_one("#portfolio-body", Static).update(body)


class RiskPanel(Vertical):
    """Drawdown, VaR, CVaR, Sharpe, Sortino, and Risk of Ruin, all from a
    Monte Carlo simulation over live opportunities (ADR-0013) -- the basis
    line is always rendered so the numbers never read as a realized track
    record. Plus the risk gate's own running disposition."""

    DEFAULT_CSS = """
    RiskPanel { border: round $warning; padding: 0 1; }
    """

    def compose(self) -> ComposeResult:
        yield Static(id="risk-body")

    def on_mount(self) -> None:
        self.border_title = "RISK"

    def refresh_from(self, snapshot: RiskSnapshot) -> None:
        def fmt(value: float | None, pct: bool = False) -> str:
            if value is None:
                return "—"
            return f"{value * 100:.2f}%" if pct else f"{value:.3f}"

        body = (
            f"{snapshot.basis}\n"
            f"Risk of Ruin:    {fmt(snapshot.risk_of_ruin, pct=True)}\n"
            f"Sharpe:          {fmt(snapshot.sharpe_ratio)}\n"
            f"Sortino:         {fmt(snapshot.sortino_ratio)}\n"
            f"Exp. Max DD:     {fmt(snapshot.expected_max_drawdown, pct=True)}\n"
            f"VaR (95%):       {fmt(snapshot.value_at_risk, pct=True)}\n"
            f"CVaR (95%):      {fmt(snapshot.conditional_value_at_risk, pct=True)}\n"
            f"\n"
            f"Gate: {snapshot.approved_count} approved / "
            f"{snapshot.shrunk_count} shrunk / {snapshot.vetoed_count} vetoed\n"
            f"Last: {snapshot.last_gate_reason or '—'}"
        )
        self.query_one("#risk-body", Static).update(body)


class SystemHealthPanel(Vertical):
    """Provider status, event throughput, latency, and dropped events --
    read straight off `EventBus.sequence`/`.failures` and each event's own
    two timestamps, never a second measurement of the same thing."""

    DEFAULT_CSS = """
    SystemHealthPanel { border: round $accent; padding: 0 1; }
    """

    def compose(self) -> ComposeResult:
        yield Static(id="health-body")

    def on_mount(self) -> None:
        self.border_title = "SYSTEM HEALTH"

    def refresh_from(self, snapshot: SystemHealthSnapshot) -> None:
        status_style = "bold green" if snapshot.provider_status == "streaming" else _MUTED
        dropped_style = "bold red" if snapshot.dropped_events else _MUTED
        topics = ", ".join(
            f"{topic.value}={count}" for topic, count in snapshot.events_per_topic.items() if count
        )
        body = Text()
        body.append("Status: ")
        body.append(f"{snapshot.provider_status.upper()}\n", style=status_style)
        body.append(f"Events: {snapshot.total_events}  ({topics or 'none yet'})\n")
        body.append(f"Throughput: {snapshot.events_per_second:.2f} events/sec\n")
        last_latency = (
            "—"
            if snapshot.last_latency_seconds is None
            else f"{snapshot.last_latency_seconds * 1000:.1f} ms"
        )
        mean_latency = (
            "—"
            if snapshot.mean_latency_seconds is None
            else f"{snapshot.mean_latency_seconds * 1000:.1f} ms"
        )
        body.append(f"Latency: last {last_latency}, mean {mean_latency}\n")
        body.append("Dropped: ")
        body.append(f"{snapshot.dropped_events}", style=dropped_style)
        self.query_one("#health-body", Static).update(body)


class ActivityLogPanel(Vertical):
    """A running, color-coded log of everything the other panels
    summarize: recommendations, stake changes, gate rejections, odds
    movement, and model updates. Appends only new entries since the last
    refresh -- never rewritten in full."""

    DEFAULT_CSS = """
    ActivityLogPanel { border: round $accent; padding: 0 1; height: 100%; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._written = 0

    def compose(self) -> ComposeResult:
        yield RichLog(id="activity-log", markup=True, wrap=False, max_lines=2000)

    def on_mount(self) -> None:
        self.border_title = "ACTIVITY LOG"

    def refresh_from(self, entries: tuple[ActivityEntry, ...]) -> None:
        log = self.query_one(RichLog)
        for entry in entries[self._written :]:
            style = _ACTIVITY_STYLE.get(entry.kind, "white")
            timestamp = entry.at.strftime("%H:%M:%S")
            log.write(Text(f"[{timestamp}] {entry.kind:<14} {entry.message}", style=style))
        self._written = len(entries)


class DashboardApp(App[None]):
    """The live trading dashboard. Construct with an already-wired `bus`
    and `state` -- `state` must have been constructed (and therefore
    subscribed) first, so its subscription runs before this app's own on
    every event (`EventBus.publish` delivers in subscription order)."""

    CSS = """
    Screen { background: $surface; }
    #main { height: 1fr; }
    #left { width: 62%; }
    #right { width: 38%; }
    #right-top { height: 40%; }
    RecommendationPanel { height: 1fr; }
    FixturesPanel { height: 40%; }
    MarketMonitorPanel { height: 1fr; }
    ActivityLogPanel { height: 12; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("q", "quit", "Quit"),
        Binding("ctrl+c", "quit", "Quit", show=False),
    ]

    TITLE = "SOCCER QUANT -- LIVE PAPER TRADING TERMINAL"

    def __init__(self, *, bus: EventBus, state: TerminalState) -> None:
        super().__init__()
        self._bus = bus
        self._state = state
        self._app_thread_id: int | None = None
        self._bus_subscription: Subscription | None = None

        self._fixtures = FixturesPanel()
        self._monitor = MarketMonitorPanel()
        self._recommendations = RecommendationPanel()
        self._portfolio = PortfolioPanel()
        self._risk = RiskPanel()
        self._health = SystemHealthPanel()
        self._activity = ActivityLogPanel()

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="main"):
            with Vertical(id="left"):
                yield self._fixtures
                yield self._recommendations
            with Vertical(id="right"):
                with Horizontal(id="right-top"):
                    yield self._portfolio
                    yield self._risk
                yield self._monitor
                yield self._health
        yield self._activity
        yield Footer()

    def on_mount(self) -> None:
        self._app_thread_id = threading.get_ident()
        self._bus_subscription = self._bus.subscribe(
            self._on_stream_event, topics=[Topic.ODDS, Topic.RECOMMENDATION]
        )
        self._repaint_all()

    def on_unmount(self) -> None:
        if self._bus_subscription is not None:
            self._bus_subscription.cancel()
        self._state.stop()

    def _on_stream_event(self, event: StreamEvent) -> None:
        if threading.get_ident() == self._app_thread_id:
            self._repaint_for(event.topic)
        else:
            self.call_from_thread(self._repaint_for, event.topic)

    def _repaint_all(self) -> None:
        self._repaint_for(Topic.ODDS)
        self._repaint_for(Topic.RECOMMENDATION)

    def _repaint_for(self, topic: Topic) -> None:
        if topic == Topic.ODDS:
            self._fixtures.refresh_from(self._state.fixtures())
            self._monitor.refresh_from(self._state.recent_ticks())
        elif topic == Topic.RECOMMENDATION:
            self._recommendations.refresh_from(self._state.recommendations())
            self._portfolio.refresh_from(self._state.portfolio())
            self._risk.refresh_from(self._state.risk())
        self._activity.refresh_from(self._state.activity_log())
        self._health.refresh_from(self._state.system_health())

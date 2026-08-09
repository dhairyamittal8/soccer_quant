"""The live trading dashboard's `Textual` application (M14 commit 4,
ADR-0013).

Every widget reads `TerminalState`, never the bus directly. This module
owns exactly one bus subscription of its own -- for `Topic.ODDS` and
`Topic.RECOMMENDATION`, the same two topics `TerminalState` subscribes to
-- used purely to know *which panels have new data to show*;
`TerminalState`'s own subscription is what mutates state, and it is
constructed (and therefore subscribed) before this app subscribes, so the
bus's own "delivered in subscription order" guarantee
(`streaming/events.py`) means state is always current by the time this
app's handler marks a topic dirty for the same event.

**Thread bridging, not polling for data.** A real feed publishes from its
own thread (`pipelines.live_loop`'s own docstring; ADR-0012). Textual owns
an asyncio loop on whichever thread started it. `on_mount` records that
thread's identity once; the bus handler compares against it on every event
and marshals through `call_from_thread` only when the publishing thread is
a different one.

**Repaints are rate-capped; state updates are not.** `_REPAINT_HZ`'s own
docstring has the measurement: profiling this dashboard against a real
replay found over half of total CPU time inside Textual's own `DataTable`
rendering, once events arrived faster than a few hundred per second,
because a repaint on every single event repaints rows that have not
changed again since the last one. A `set_interval` timer flushes whatever
`Topic`s arrived since its last tick -- this asks "what already happened
that is not shown yet," never "has anything happened," so it is not the
poll-the-bus-for-new-data pattern `pipelines.live_loop` and `TerminalState`
both avoid; it is the same distinction between data rate and frame rate
every real terminal or GUI draws. An idle dashboard repaints nothing.

**Panels only repaint for the topics that touch them.** `Topic.ODDS`
repaints the fixtures/market-monitor panels; `Topic.RECOMMENDATION`
repaints the opportunities/recommendation/portfolio/risk panels. Both
repaint the activity log and system health, since both can append to
either. A panel unrelated to an event's topic is never touched -- the "no
unnecessary rerenders" requirement, enforced by dispatch rather than by
hoping Textual's own diffing absorbs the waste.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Sequence
from decimal import Decimal
from typing import ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.timer import Timer
from textual.widgets import DataTable, Digits, Footer, Header, RichLog, Static

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import Runner
from soccer_quant.core.types import DecimalOdds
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
_FLASH = "bold yellow"
"""A cell whose value differs from what the *previous* repaint showed --
reuses the "just moved" yellow `MarketMonitorPanel`'s own `CHANGED` column
and the activity log's `odds_movement` entries already use, rather than
inventing a second color for the same idea. Compared against a panel-local
`dict[key, last_rendered_value]`, updated after every `refresh_from` call --
the 15 Hz repaint timer (ADR-0014) is the only clock this needs, since a
value unchanged since the *previous* repaint renders in its normal style
again on the very next one. No new timer, no state-layer change."""

_ACTIVITY_STYLE: dict[str, str] = {
    "recommendation": "white",
    "stake_change": "cyan",
    "gate_rejection": "bold red",
    "odds_movement": "yellow",
    "model_update": "magenta",
}


def _ev_text(value: float) -> Text:
    return Text(f"{value:+.3f}", style=_EV_POSITIVE if value >= 0 else _EV_NEGATIVE)


_GAUGE_WIDTH = 12
_GAUGE_GOOD = "bold green"
_GAUGE_WARN = "yellow"
_GAUGE_BAD = "bold red"


def _gauge_bar(
    value: float,
    *,
    warn: float,
    bad: float,
    higher_is_worse: bool,
    bar_lo: float,
    bar_hi: float,
    width: int = _GAUGE_WIDTH,
) -> tuple[str, str]:
    """A filled/empty block bar plus the color band `value` falls in --
    presentation over an already-computed `RiskSnapshot`/
    `SystemHealthSnapshot` field, never a second measurement of it.

    `warn`/`bad` are *display* thresholds -- the same kind of color-band
    convention a real risk terminal draws (a 5%/20% risk-of-ruin split, a
    Sharpe of 1.0 as "good"), not a recomputation: the value colored and
    filled here is exactly what `risk.metrics`/`risk.simulation` returned.
    `bar_lo`/`bar_hi` set the bar's own display range and are independent
    of `warn`/`bad` -- a value beyond either end clamps to an empty/full
    bar rather than under/overflowing it.
    """
    if higher_is_worse:
        style = _GAUGE_BAD if value >= bad else _GAUGE_WARN if value >= warn else _GAUGE_GOOD
    else:
        style = _GAUGE_BAD if value < bad else _GAUGE_WARN if value < warn else _GAUGE_GOOD
    span = bar_hi - bar_lo
    fraction = 0.0 if span <= 0 else max(0.0, min(1.0, (value - bar_lo) / span))
    filled = round(fraction * width)
    return "█" * filled + "░" * (width - filled), style


_THROUGHPUT_DISPLAY_MAX = 50.0
"""Display scale for the System Health throughput bar -- not a target or a
capacity limit, just what "full" means on screen. This dashboard sustained
~32-35 events/sec under real replay load post-fix (M14 commit 4's own
manual QA pass, `docs/HANDOFF_M14.md`), so 50 keeps a realistic sustained
rate from pinning the bar at max."""


def _intensity_bar(value: float, *, hi: float, width: int = _GAUGE_WIDTH) -> str:
    """A neutral (uncolored) magnitude bar: how full it is says nothing
    about good or bad, only how close `value` is to `hi`'s own display
    scale -- unlike `_gauge_bar`, appropriate for a metric like throughput
    where more is neither better nor worse on its own."""
    fraction = 0.0 if hi <= 0 else max(0.0, min(1.0, value / hi))
    filled = round(fraction * width)
    return "█" * filled + "░" * (width - filled)


_SPARK_BLOCKS = "▁▂▃▄▅▆▇█"
_SPARKLINE_WIDTH = 24
"""Displayed points, independent of `FixtureBook.history`'s own storage
bound (`_PRICE_HISTORY_LENGTH` = 60): the state layer keeps more than one
row can legibly show, and this panel takes only the most recent slice --
the same "store more than you render" split `RecommendationPanel`'s own
`_DISPLAY_LIMIT` already establishes against its fuller `TerminalState`
history."""


def _sparkline(values: Sequence[Decimal]) -> str:
    """A compact trend as 8-level Unicode blocks -- real values only,
    never interpolated. Used for both `FixturesPanel`'s per-runner price
    trend (a `DataTable` cell) and `PortfolioPanel`'s available-bankroll
    trend (plain text). `Textual`'s own `Sparkline` widget cannot be
    embedded inside a `DataTable` cell (it is a `Widget`, not a Rich
    renderable a table cell can hold), so this renders the same idea as
    plain text everywhere -- the same technique `FixturesPanel`'s movement
    glyph and `MarketMonitorPanel`'s `CHANGED` marker already use for
    compact, table-cell-native signal.

    Fewer than two points has no trend to show (a single block would imply
    one, not state one), so this returns empty rather than a misleadingly
    flat glyph.
    """
    if len(values) < 2:
        return ""
    floats = [float(value) for value in values[-_SPARKLINE_WIDTH:]]
    low, high = min(floats), max(floats)
    if high == low:
        return _SPARK_BLOCKS[0] * len(floats)
    span = high - low
    return "".join(
        _SPARK_BLOCKS[round((value - low) / span * (len(_SPARK_BLOCKS) - 1))] for value in floats
    )


class FixturesPanel(Vertical):
    """Live Fixtures: one row per fixture-market-bookmaker-selection, with
    the book's current price and a movement glyph. Updated incrementally,
    one row/cell at a time, since odds are this dashboard's highest-rate
    topic. A price that changed since the *previous* repaint flashes
    (`_FLASH`) for exactly one repaint cycle, so a tick is visible even at
    15 Hz rather than only inferable from the (persistent) movement glyph.
    """

    DEFAULT_CSS = """
    FixturesPanel { border: round $accent; padding: 0 1; }
    """

    _COLUMNS = ("Fixture", "Mkt", "Book", "Sel", "Price", "Trend", "Move", "Ticks")

    def __init__(self) -> None:
        super().__init__()
        self._last_rendered_price: dict[str, DecimalOdds] = {}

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
                just_changed = self._last_rendered_price.get(key) != price
                price_text = Text(f"{price:.2f}", style=_FLASH if just_changed else "")
                self._last_rendered_price[key] = price
                trend = Text(_sparkline(book.trend(runner)), style=glyph_style)
                if key in table.rows:
                    table.update_cell(key, col["Price"], price_text)
                    table.update_cell(key, col["Trend"], trend)
                    table.update_cell(key, col["Move"], Text(glyph, style=glyph_style))
                    table.update_cell(key, col["Ticks"], str(book.update_count))
                else:
                    table.add_row(
                        str(book.fixture_id)[-12:],
                        book.market.market_type.value,
                        book.bookmaker,
                        str(runner.selection),
                        price_text,
                        trend,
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


class OpportunitiesPanel(Vertical):
    """The best live opportunities right now, ranked by expected value
    descending -- `TerminalState.live_edges()`'s own definition: the latest
    *actionable* recommendation per selection. This is "what to look at
    first"; `RecommendationPanel` below remains the full chronological
    audit trail of every verdict, actionable or not.

    Rebuilt in full on every refresh, unlike `FixturesPanel`'s incremental
    `update_cell`: ranking order can change on any event (a new EV can
    displace another selection's row), so there is no stable row identity
    to update in place. This stays cheap for the same reason
    `MarketMonitorPanel`'s own `clear()`-per-refresh does: row count is
    bounded by the number of distinct live actionable selections, not by
    event history.
    """

    DEFAULT_CSS = """
    OpportunitiesPanel { border: round $success; padding: 0 1; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._last_rendered_ev: dict[tuple[CanonicalId, Runner], float] = {}

    def compose(self) -> ComposeResult:
        yield DataTable(
            id="opportunities-table", zebra_stripes=True, cursor_type="row", show_cursor=False
        )

    def on_mount(self) -> None:
        self.border_title = "TOP OPPORTUNITIES"
        table = self.query_one(DataTable)
        table.add_columns("#", "Fixture", "Mkt", "Book", "Sel", "EV", "Kelly%", "Stake", "Conf")

    def refresh_from(self, edges: tuple[RecommendationUpdate, ...]) -> None:
        table = self.query_one(DataTable)
        table.clear()
        for rank, update in enumerate(edges, start=1):
            key = (update.fixture_id, update.runner)
            just_changed = self._last_rendered_ev.get(key) != update.expected_value
            normal_style = _EV_POSITIVE if update.expected_value >= 0 else _EV_NEGATIVE
            ev_style = _FLASH if just_changed else normal_style
            table.add_row(
                str(rank),
                str(update.fixture_id)[-12:],
                update.runner.market.market_type.value,
                update.bookmaker,
                str(update.runner.selection),
                Text(f"{update.expected_value:+.3f}", style=ev_style),
                f"{update.kelly_fraction * 100:.1f}",
                f"{update.stake:.2f}",
                f"{update.recommendation.prediction.confidence:.2f}",
            )
        self._last_rendered_ev = {
            (update.fixture_id, update.runner): update.expected_value for update in edges
        }


class RecommendationPanel(Vertical):
    """The recommendation feed, newest first: BUY/SKIP, EV, Kelly %,
    stake, confidence, model version, and experiment lineage.

    Displays the most recent `_DISPLAY_LIMIT` rather than the full,
    larger `TerminalState.recommendations()` history it is handed: a
    `DataTable` has no cheap "insert at the top" operation, so a
    newest-first feed rebuilds on every event by construction, and that
    rebuild's cost is proportional to how many rows it touches. At the
    full 200-row history cap, rebuilding on every recommendation --
    which a single re-priced book can publish several of at once
    (`pipelines.live_loop`'s own "one selection moving re-prices the
    whole book") -- measurably throttled the feed under sustained load
    (M14 commit 4's own manual QA pass). No human reads 200 rows of a
    live terminal feed either way; the full history stays available
    from `TerminalState` itself for any consumer that needs it.
    """

    DEFAULT_CSS = """
    RecommendationPanel { border: round $accent; padding: 0 1; }
    """

    _DISPLAY_LIMIT = 40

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
        for update in updates[: self._DISPLAY_LIMIT]:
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
    PortfolioPanel Digits { color: $success; height: auto; }
    PortfolioPanel VerticalScroll { height: 1fr; }
    """

    def compose(self) -> ComposeResult:
        yield Digits("0.00", id="bankroll-digits")
        with VerticalScroll():
            yield Static(id="portfolio-body")

    def on_mount(self) -> None:
        self.border_title = "PORTFOLIO"

    def refresh_from(
        self, snapshot: PortfolioSnapshot, available_trend: tuple[Decimal, ...] = ()
    ) -> None:
        self.query_one("#bankroll-digits", Digits).update(f"{snapshot.bankroll:.2f}")
        realized = "—" if snapshot.realized_pnl is None else f"{snapshot.realized_pnl:.2f}"
        unrealized = "—" if not snapshot.unrealized_pnl_available else "n/a"
        trend = _sparkline(available_trend)
        body = (
            f"Exposure:    {snapshot.exposure:.2f}\n"
            f"Available:   {snapshot.available_bankroll:.2f}"
            f"{f'  {trend}' if trend else ''}\n"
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
        with VerticalScroll():
            yield Static(id="risk-body")

    def on_mount(self) -> None:
        self.border_title = "RISK"

    # (label, snapshot field, is-a-percentage, warn threshold, bad threshold,
    # higher-is-worse, bar display lo, bar display hi) -- see `_gauge_bar`
    # for what warn/bad/bar_lo/bar_hi mean. Sharpe and Sortino share one
    # band (a naive >=1 "good"/<0 "bad" split is the same rough convention
    # for both; refining it, if ever, is a display-only change here).
    _GAUGES: ClassVar[tuple[tuple[str, str, bool, float, float, bool, float, float], ...]] = (
        ("Risk of Ruin:", "risk_of_ruin", True, 0.05, 0.20, True, 0.0, 0.30),
        ("Sharpe:", "sharpe_ratio", False, 1.0, 0.0, False, -1.0, 2.0),
        ("Sortino:", "sortino_ratio", False, 1.0, 0.0, False, -1.0, 2.0),
        ("Exp. Max DD:", "expected_max_drawdown", True, 0.10, 0.25, True, 0.0, 0.50),
        ("VaR (95%):", "value_at_risk", True, 0.10, 0.25, True, 0.0, 0.50),
        ("CVaR (95%):", "conditional_value_at_risk", True, 0.10, 0.25, True, 0.0, 0.50),
    )

    def refresh_from(self, snapshot: RiskSnapshot) -> None:
        def fmt(value: float | None, pct: bool = False) -> str:
            if value is None:
                return "—"
            if math.isnan(value):
                return "n/a"
            if math.isinf(value):
                # A real, not-fabricated result: `risk.metrics
                # .sortino_ratio` returns this when the simulated paths
                # have zero downside deviation -- every path finished at
                # or above the target return, so the ratio is
                # mathematically unbounded. Rendered as "∞", not
                # Python's own "inf" string.
                return "∞" if value > 0 else "-∞"
            return f"{value * 100:.2f}%" if pct else f"{value:.3f}"

        body = Text(f"{snapshot.basis}\n")
        for label, field, pct, warn, bad, higher_is_worse, bar_lo, bar_hi in self._GAUGES:
            value: float | None = getattr(snapshot, field)
            body.append(f"{label:<15}")
            # A bar is only meaningful for a finite number -- None/nan/inf
            # keep the same plain `fmt()` text a gauge cannot represent.
            if value is not None and not math.isnan(value) and not math.isinf(value):
                bar, style = _gauge_bar(
                    value,
                    warn=warn,
                    bad=bad,
                    higher_is_worse=higher_is_worse,
                    bar_lo=bar_lo,
                    bar_hi=bar_hi,
                )
                body.append(bar, style=style)
                body.append(" ")
                body.append(fmt(value, pct=pct), style=style)
            else:
                body.append(fmt(value, pct=pct))
            body.append("\n")
        body.append(
            f"\nGate: {snapshot.approved_count} approved / "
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
        throughput_bar = _intensity_bar(snapshot.events_per_second, hi=_THROUGHPUT_DISPLAY_MAX)
        body.append(f"Throughput: {throughput_bar} {snapshot.events_per_second:.2f} events/sec\n")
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
    #right-top { height: 55%; }
    RecommendationPanel { height: 1fr; }
    OpportunitiesPanel { height: 28%; }
    FixturesPanel { height: 32%; }
    MarketMonitorPanel { height: 1fr; }
    ActivityLogPanel { height: 12; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("q", "quit", "Quit"),
        Binding("ctrl+c", "quit", "Quit", show=False),
    ]

    TITLE = "SOCCER QUANT -- LIVE PAPER TRADING TERMINAL"

    _REPAINT_HZ = 15
    """Screen repaints are capped at this rate; state updates are not.

    Profiling this dashboard against a real replay (M14 commit 4's own
    manual QA pass) found over half of total CPU time inside Textual's own
    `DataTable` cell-rendering pipeline -- not this module's code -- once
    events arrived faster than a few hundred per second. Every mutation
    (`update_cell`, `add_row`, `clear`) invalidates that widget's visible
    viewport, so calling `refresh_from` once per event repaints the same
    rows again on the very next event, often before a human eye could
    register the first paint. `TerminalState` still applies every single
    event synchronously and loses nothing -- only *how often the screen is
    told to redraw* is capped, decoupled from *how often the model
    changes*, the same distinction every real terminal or GUI draws
    between its data and its frame rate. No panel ever shows stale data
    for longer than one repaint interval, and idle periods repaint
    nothing at all (`_flush_repaints` returns immediately when nothing is
    dirty)."""

    def __init__(self, *, bus: EventBus, state: TerminalState) -> None:
        super().__init__()
        self._bus = bus
        self._state = state
        self._app_thread_id: int | None = None
        self._bus_subscription: Subscription | None = None
        self._repaint_timer: Timer | None = None
        self._dirty_topics: set[Topic] = set()

        self._opportunities = OpportunitiesPanel()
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
                yield self._opportunities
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
        self._repaint_timer = self.set_interval(1 / self._REPAINT_HZ, self._flush_repaints)
        self._dirty_topics.update((Topic.ODDS, Topic.RECOMMENDATION))
        self._flush_repaints()

    def on_unmount(self) -> None:
        # Stopping the bus subscription first means no *new* event can
        # mark a topic dirty once this returns. The interval timer is
        # still stopped explicitly rather than left to Textual's own
        # teardown: found running this dashboard against a real replay
        # (M14 commit 4's own manual QA pass) that a tick already queued
        # before `on_unmount` runs can still fire mid-teardown, by which
        # point a panel's child widgets may already be removed --
        # `_flush_repaints`'s own `is_running` guard is the second layer
        # against that same race, since stopping a timer here does not
        # retroactively cancel a callback already scheduled.
        if self._bus_subscription is not None:
            self._bus_subscription.cancel()
        if self._repaint_timer is not None:
            self._repaint_timer.stop()
        self._state.stop()

    def _on_stream_event(self, event: StreamEvent) -> None:
        if threading.get_ident() == self._app_thread_id:
            self._mark_dirty(event.topic)
        else:
            self.call_from_thread(self._mark_dirty, event.topic)

    def _mark_dirty(self, topic: Topic) -> None:
        """A plain Python-level wrapper around `set.add`, not passed to
        `call_from_thread` directly: `set.add` is a C built-in method with
        no introspectable signature, and Textual's `invoke` machinery
        calls `inspect.signature()` on whatever it is handed to work out
        how to call it. Passing the bound built-in directly raises
        `ValueError: no signature found for builtin ...` -- caught and
        silently recorded in `EventBus.failures` rather than crashing
        (ADR-0012's own subscriber isolation), which is exactly why this
        went unnoticed until this dashboard's own manual QA pass looked
        at `bus.failures` after a real cross-thread run rather than
        trusting a green test suite.
        """
        self._dirty_topics.add(topic)

    def _flush_repaints(self) -> None:
        """Repaint whatever `_on_stream_event` marked dirty since the
        last tick, once, at `_REPAINT_HZ` -- never on a timer that polls
        the bus or `TerminalState` for whether anything happened, only on
        one that asks "what already arrived that I haven't shown yet."

        `on_unmount` stops this timer, but stopping a timer does not
        retroactively cancel a tick already scheduled: a real crash,
        found running this dashboard against a real replay (M14 commit
        4's own manual QA pass), was this callback firing after a
        panel's child widgets were already torn down. `is_running` is
        the second, unconditional guard against that same race.
        """
        if not self.is_running or not self._dirty_topics:
            return
        topics, self._dirty_topics = self._dirty_topics, set()

        # A third, unconditional layer against the same teardown race:
        # even `is_running` is a best-effort flag, not a guarantee no
        # widget has been removed from the tree at this exact instant.
        # A panel that briefly fails to repaint during shutdown is a
        # cosmetic non-event; an unhandled `NoMatches` crashing the whole
        # app over it is not an acceptable trade for that guarantee.
        try:
            if Topic.ODDS in topics:
                self._fixtures.refresh_from(self._state.fixtures())
                self._monitor.refresh_from(self._state.recent_ticks())
            if Topic.RECOMMENDATION in topics:
                self._opportunities.refresh_from(self._state.live_edges())
                self._recommendations.refresh_from(self._state.recommendations())
                self._portfolio.refresh_from(
                    self._state.portfolio(), self._state.available_bankroll_trend()
                )
                self._risk.refresh_from(self._state.risk())
            self._activity.refresh_from(self._state.activity_log())
            self._health.refresh_from(self._state.system_health())
        except NoMatches:
            pass

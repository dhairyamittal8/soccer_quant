"""Event-driven aggregate state for the live trading dashboard
(M14 commit 4, ADR-0013).

`TerminalState` is the one thing every dashboard panel reads. It has no
`Textual` import and no rendering logic of its own -- it is a plain,
lock-protected aggregate over `Topic.ODDS` and `Topic.RECOMMENDATION`
events, exactly as `LiveOddsBook` and `LiveTradingLoop` are lock-protected
aggregates over the same bus. That separation is what makes the state
testable without a terminal, and what lets `app.py` decide, per event,
whether it is already on the right thread to touch a widget or must
marshal through `call_from_thread` (ADR-0013) -- the state update itself
needs no such decision, since it never touches Textual.

**Only two topics have a producer today** (`Topic.ODDS` from M14 commit 2,
`Topic.RECOMMENDATION` from M14 commit 3), and this module reads only
those two. It adds no producer for `Topic.BANKROLL`, `.EXPECTED_VALUE`,
`.CLOSING_LINE_VALUE`, `.RISK`, `.MODEL_DECISION`, or `.LOG` -- exactly
ADR-0012's own deferral, left exactly where it was.

**Every number here is either read straight off a published event or
composed from an existing module in `risk/` or `pricing/` -- never
reimplemented.** Two consequences follow directly:

- Realized P&L and CLV are not shown as numbers, because nothing settles a
  live paper bet today (`pricing.settlement` needs a final outcome this
  loop never produces) and CLV tracking (M11 commit 3) is not wired into
  the live loop. `PortfolioSnapshot.realized_pnl` and
  `.unrealized_pnl_available` say so explicitly rather than presenting a
  fabricated figure.
- The risk panel's Sharpe/Sortino/max-drawdown/VaR/CVaR describe a Monte
  Carlo *simulation* over the live opportunities seen so far
  (`risk.simulation.monte_carlo_bankroll_simulation`,
  `risk.metrics.returns_from_bankroll_paths`), not a realized track
  record. `RiskSnapshot.basis` says so, and the dashboard must render it
  alongside the numbers rather than let them read as realized performance.
"""

from __future__ import annotations

import statistics
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import Market, Runner
from soccer_quant.core.types import DecimalOdds, UtcDatetime
from soccer_quant.pipelines.live_loop import RecommendationUpdate
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.risk.gate import Order, Position, positions_from_orders
from soccer_quant.risk.metrics import (
    conditional_value_at_risk,
    maximum_drawdown,
    returns_from_bankroll_paths,
    sharpe_ratio,
    sortino_ratio,
    value_at_risk,
)
from soccer_quant.risk.simulation import monte_carlo_bankroll_simulation
from soccer_quant.risk.staking import StakingPolicy
from soccer_quant.streaming.events import EventBus, OddsUpdate, StreamEvent, Subscription, Topic

if TYPE_CHECKING:
    from soccer_quant.pipelines.live_loop import LiveTradingLoop

_DEFAULT_MC_SIMULATIONS = 500
_MIN_EVALUATIONS_FOR_RISK = 2
"""`risk.metrics.sharpe_ratio`/`.sortino_ratio`'s own minimum length."""


def _movement_glyph(previous: DecimalOdds | None, current: DecimalOdds) -> str:
    """ "▲"/"▼"/"·" for one runner's last recorded price move."""
    if previous is None or current == previous:
        return "·"
    return "▲" if current > previous else "▼"


@dataclass(slots=True)
class FixtureBook:
    """One fixture-market-bookmaker's current and previous prices --
    what the Live Fixtures and Market Monitor panels both read, kept as
    one book because they describe the same underlying state at two
    granularities (a summary versus every tick)."""

    fixture_id: CanonicalId
    market: Market
    bookmaker: str
    latest: dict[Runner, DecimalOdds] = field(default_factory=dict)
    previous: dict[Runner, DecimalOdds] = field(default_factory=dict)
    last_observed_at: UtcDatetime | None = None
    last_latency_seconds: float | None = None
    update_count: int = 0

    def movement(self, runner: Runner) -> str:
        return _movement_glyph(self.previous.get(runner), self.latest[runner])


@dataclass(frozen=True, slots=True)
class MarketTick:
    """One odds arrival, kept for the Market Monitor's tick-by-tick view."""

    fixture_id: CanonicalId
    market: Market
    bookmaker: str
    runner: Runner
    price: DecimalOdds
    changed: bool
    """`False` if this arrival republished the same price already known --
    the common case at high tick rates (`pipelines.live_loop`'s own
    reasoning), surfaced here rather than hidden so an operator can see
    a feed that is ticking but not moving."""
    latency_seconds: float
    observed_at: UtcDatetime


@dataclass(frozen=True, slots=True)
class ActivityEntry:
    """One line for the Activity Log: what happened, and what kind, so
    the UI can color-code without re-deriving the kind from the message."""

    at: UtcDatetime
    kind: str
    """One of: "recommendation", "stake_change", "gate_rejection",
    "odds_movement", "model_update"."""
    message: str


@dataclass(frozen=True, slots=True)
class PortfolioSnapshot:
    bankroll: Decimal
    exposure: Decimal
    available_bankroll: Decimal
    positions: tuple[Position, ...]
    open_order_count: int
    realized_pnl: Decimal | None
    """`None` -- no settlement feed reaches the live loop today (ADR-0013).
    Never a fabricated figure."""
    unrealized_pnl_available: bool = False


@dataclass(frozen=True, slots=True)
class RiskSnapshot:
    """Simulated portfolio risk over the live opportunities seen so far.

    `None` fields mean fewer than two actionable recommendations have
    arrived yet -- `sharpe_ratio`/`sortino_ratio`'s own minimum length,
    the same guard `risk.metrics.portfolio_risk_metrics` applies to a
    realized bet sequence.
    """

    basis: str
    """Always states this is simulated, and over how many paths/
    opportunities -- e.g. "Simulated (Monte Carlo, 500 paths x 12
    opportunities)". Rendered next to the numbers, never omitted."""
    risk_of_ruin: float | None
    sharpe_ratio: float | None
    sortino_ratio: float | None
    expected_max_drawdown: float | None
    value_at_risk: float | None
    conditional_value_at_risk: float | None
    approved_count: int
    shrunk_count: int
    vetoed_count: int
    last_gate_reason: str | None


@dataclass(frozen=True, slots=True)
class SystemHealthSnapshot:
    provider_status: str
    """"streaming" once at least one event has arrived, "idle" before."""
    total_events: int
    events_per_topic: dict[Topic, int]
    events_per_second: float
    """Over the trailing `throughput_window`."""
    last_latency_seconds: float | None
    mean_latency_seconds: float | None
    dropped_events: int
    """`len(EventBus.failures)` -- subscriber exceptions the bus isolated
    (ADR-0012), read directly rather than re-counted."""


class TerminalState:
    """Lock-protected aggregate over the live event stream. Subscribes
    itself to `bus` for `Topic.ODDS` and `Topic.RECOMMENDATION` on
    construction; call `.stop()` to unsubscribe.

    Thread-safe on the same terms as `LiveOddsBook`/`LiveTradingLoop`: the
    bus may deliver from a feed thread while a panel reads a snapshot from
    the rendering thread.
    """

    def __init__(
        self,
        *,
        bus: EventBus,
        initial_bankroll: Decimal,
        staking_policy: StakingPolicy,
        loop: LiveTradingLoop | None = None,
        recommendation_feed_limit: int = 200,
        activity_log_limit: int = 500,
        throughput_window: timedelta = timedelta(seconds=10),
        mc_simulations: int = _DEFAULT_MC_SIMULATIONS,
        mc_recompute_every: int = 5,
        mc_seed: int | None = None,
        odds_movement_threshold: Decimal = Decimal("0.02"),
    ) -> None:
        """
        Args:
            bus: Where odds and recommendations arrive; also read directly
                for `.sequence` and `.failures` in the health snapshot.
            initial_bankroll: Starting bankroll, used until `loop` (if
                given) reports a different one.
            staking_policy: The policy the Monte Carlo risk simulation
                sizes each simulated bet with -- the same policy the live
                loop itself stakes with, passed by the caller rather than
                re-derived here.
            loop: If given, `.bankroll` is read fresh on every event this
                state applies -- a property read, not a poll, since it
                only happens when a real event triggers it.
            odds_movement_threshold: Fractional price change (e.g. `0.02`
                = 2%) above which an odds tick is logged to the activity
                feed as a "odds_movement" entry, so noise from sub-tick
                rounding does not flood the log.

        `app.py` learns when to redraw from its own, separate bus
        subscription (ADR-0013) rather than a callback threaded through
        here -- one fewer coupling between this framework-agnostic
        aggregate and the rendering layer above it.
        """
        self._bus = bus
        self._loop = loop
        self._policy = staking_policy
        self._recommendation_limit = recommendation_feed_limit
        self._throughput_window = throughput_window
        self._mc_simulations = mc_simulations
        self._mc_recompute_every = mc_recompute_every
        self._mc_seed = mc_seed
        self._movement_threshold = odds_movement_threshold

        self._lock = threading.RLock()
        self.bankroll = initial_bankroll

        self._books: dict[tuple[CanonicalId, Market, str], FixtureBook] = {}
        self._ticks: deque[MarketTick] = deque(maxlen=1000)

        self._recommendations: deque[RecommendationUpdate] = deque(maxlen=recommendation_feed_limit)
        self._activity: deque[ActivityEntry] = deque(maxlen=activity_log_limit)

        self._orders: list[Order] = []
        self._last_stake: dict[tuple[CanonicalId, Runner], Decimal] = {}
        self._last_model_version: dict[tuple[CanonicalId, Market], str] = {}

        self._evaluations: list[ExpectedValue] = []
        self._mc_basis = "Simulated (Monte Carlo) -- awaiting 2+ actionable recommendations"
        self._mc_risk_of_ruin: float | None = None
        self._mc_sharpe: float | None = None
        self._mc_sortino: float | None = None
        self._mc_expected_max_drawdown: float | None = None
        self._mc_var: float | None = None
        self._mc_cvar: float | None = None

        self._approved_count = 0
        self._shrunk_count = 0
        self._vetoed_count = 0
        self._last_gate_reason: str | None = None

        self._total_events = 0
        self._events_per_topic: dict[Topic, int] = dict.fromkeys(Topic, 0)
        self._arrivals: deque[UtcDatetime] = deque(maxlen=5000)
        self._latencies: deque[float] = deque(maxlen=200)
        self._last_latency: float | None = None

        self._subscription: Subscription = bus.subscribe(
            self._on_event, topics=[Topic.ODDS, Topic.RECOMMENDATION]
        )

    def stop(self) -> None:
        """Unsubscribe from the bus. Idempotent."""
        self._subscription.cancel()

    # -- event handling ----------------------------------------------------

    def _on_event(self, event: StreamEvent) -> None:
        latency = (event.published_at - event.occurred_at).total_seconds()
        with self._lock:
            self._total_events += 1
            self._events_per_topic[event.topic] = self._events_per_topic.get(event.topic, 0) + 1
            self._arrivals.append(event.published_at)
            self._latencies.append(latency)
            self._last_latency = latency

            if self._loop is not None:
                self.bankroll = self._loop.bankroll

            payload = event.payload
            if isinstance(payload, OddsUpdate):
                self._apply_odds(payload, latency_seconds=latency)
            elif isinstance(payload, RecommendationUpdate):
                self._apply_recommendation(payload, at=event.occurred_at)

    def _apply_odds(self, update: OddsUpdate, *, latency_seconds: float) -> None:
        quote = update.quote
        key = (quote.fixture_id, quote.runner.market, quote.bookmaker)
        book = self._books.get(key)
        if book is None:
            book = FixtureBook(
                fixture_id=quote.fixture_id, market=quote.runner.market, bookmaker=quote.bookmaker
            )
            self._books[key] = book

        previous_price = book.latest.get(quote.runner)
        changed = previous_price is None or previous_price != quote.price
        if changed and previous_price is not None:
            book.previous[quote.runner] = previous_price
        book.latest[quote.runner] = quote.price
        book.last_observed_at = quote.observed_at
        book.last_latency_seconds = latency_seconds
        book.update_count += 1

        self._ticks.append(
            MarketTick(
                fixture_id=quote.fixture_id,
                market=quote.runner.market,
                bookmaker=quote.bookmaker,
                runner=quote.runner,
                price=quote.price,
                changed=changed,
                latency_seconds=latency_seconds,
                observed_at=quote.observed_at,
            )
        )

        if changed and previous_price is not None and previous_price != Decimal("0"):
            move = abs(quote.price - previous_price) / previous_price
            if move >= self._movement_threshold:
                direction = "up" if quote.price > previous_price else "down"
                self._activity.append(
                    ActivityEntry(
                        at=quote.observed_at,
                        kind="odds_movement",
                        message=(
                            f"{quote.bookmaker} {quote.runner.market.market_type.value} "
                            f"{quote.runner.selection} moved {direction} "
                            f"{previous_price} -> {quote.price}"
                        ),
                    )
                )

    def _apply_recommendation(self, update: RecommendationUpdate, *, at: UtcDatetime) -> None:
        self._recommendations.appendleft(update)

        verdict = "BUY" if update.is_actionable else "SKIP"
        self._activity.append(
            ActivityEntry(
                at=at,
                kind="recommendation",
                message=(
                    f"{verdict} {update.bookmaker} {update.runner.market.market_type.value} "
                    f"{update.runner.selection} EV={update.expected_value:+.3f} "
                    f"stake={update.stake}"
                ),
            )
        )

        model_key = (update.fixture_id, update.runner.market)
        previous_model = self._last_model_version.get(model_key)
        if previous_model is not None and previous_model != update.model_version:
            self._activity.append(
                ActivityEntry(
                    at=at,
                    kind="model_update",
                    message=(
                        f"model for {update.runner.market.market_type.value} "
                        f"{previous_model} -> {update.model_version}"
                    ),
                )
            )
        self._last_model_version[model_key] = update.model_version

        decision = update.risk_decision
        if decision.vetoed:
            self._vetoed_count += 1
            self._last_gate_reason = decision.reason
            self._activity.append(
                ActivityEntry(
                    at=at,
                    kind="gate_rejection",
                    message=(
                        f"gate rejected {update.bookmaker} {update.runner.selection}: "
                        f"{decision.reason or 'no capacity'}"
                    ),
                )
            )
        elif decision.shrunk:
            self._shrunk_count += 1
            self._last_gate_reason = decision.reason
        elif update.is_actionable:
            self._approved_count += 1

        if update.is_actionable:
            stake_key = (update.fixture_id, update.runner)
            previous_stake = self._last_stake.get(stake_key)
            if previous_stake is not None and previous_stake != update.stake:
                self._activity.append(
                    ActivityEntry(
                        at=at,
                        kind="stake_change",
                        message=(
                            f"stake for {update.runner.selection} "
                            f"{previous_stake} -> {update.stake}"
                        ),
                    )
                )
            self._last_stake[stake_key] = update.stake

            self._orders.append(
                Order(
                    prediction=update.recommendation.prediction,
                    price=update.price,
                    stake=update.stake,
                )
            )
            self._evaluations.append(update.recommendation.evaluation)
            self._maybe_recompute_risk()

    def _maybe_recompute_risk(self) -> None:
        count = len(self._evaluations)
        if count < _MIN_EVALUATIONS_FOR_RISK:
            return
        if count != _MIN_EVALUATIONS_FOR_RISK and count % self._mc_recompute_every != 0:
            return

        result = monte_carlo_bankroll_simulation(
            self._evaluations,
            self._policy,
            initial_bankroll=self.bankroll,
            n_simulations=self._mc_simulations,
            seed=self._mc_seed,
        )
        returns = returns_from_bankroll_paths(result.paths, initial_bankroll=self.bankroll)
        drawdowns = [maximum_drawdown(path.bankroll_history) for path in result.paths]

        self._mc_basis = (
            f"Simulated (Monte Carlo, {self._mc_simulations} paths x {count} opportunities)"
        )
        self._mc_risk_of_ruin = result.risk_of_ruin
        self._mc_sharpe = sharpe_ratio(returns)
        self._mc_sortino = sortino_ratio(returns)
        self._mc_expected_max_drawdown = statistics.mean(drawdowns) if drawdowns else None
        self._mc_var = value_at_risk(returns)
        self._mc_cvar = conditional_value_at_risk(returns)

    # -- snapshots -----------------------------------------------------

    def fixtures(self) -> tuple[FixtureBook, ...]:
        with self._lock:
            return tuple(self._books.values())

    def recent_ticks(self, limit: int = 100) -> tuple[MarketTick, ...]:
        with self._lock:
            return tuple(list(self._ticks)[-limit:])

    def recommendations(self) -> tuple[RecommendationUpdate, ...]:
        with self._lock:
            return tuple(self._recommendations)

    def activity_log(self, limit: int = 200) -> tuple[ActivityEntry, ...]:
        with self._lock:
            return tuple(list(self._activity)[-limit:])

    def portfolio(self) -> PortfolioSnapshot:
        with self._lock:
            positions = positions_from_orders(tuple(self._orders))
            exposure = sum((position.staked for position in positions), Decimal("0"))
            return PortfolioSnapshot(
                bankroll=self.bankroll,
                exposure=exposure,
                available_bankroll=self.bankroll - exposure,
                positions=positions,
                open_order_count=len(self._orders),
                realized_pnl=None,
            )

    def risk(self) -> RiskSnapshot:
        with self._lock:
            return RiskSnapshot(
                basis=self._mc_basis,
                risk_of_ruin=self._mc_risk_of_ruin,
                sharpe_ratio=self._mc_sharpe,
                sortino_ratio=self._mc_sortino,
                expected_max_drawdown=self._mc_expected_max_drawdown,
                value_at_risk=self._mc_var,
                conditional_value_at_risk=self._mc_cvar,
                approved_count=self._approved_count,
                shrunk_count=self._shrunk_count,
                vetoed_count=self._vetoed_count,
                last_gate_reason=self._last_gate_reason,
            )

    def system_health(self) -> SystemHealthSnapshot:
        with self._lock:
            now = self._arrivals[-1] if self._arrivals else None
            window_start = now - self._throughput_window if now is not None else None
            in_window = (
                sum(1 for arrival in self._arrivals if arrival >= window_start)
                if window_start is not None
                else 0
            )
            per_second = (
                in_window / self._throughput_window.total_seconds()
                if self._throughput_window.total_seconds() > 0
                else 0.0
            )
            return SystemHealthSnapshot(
                provider_status="streaming" if self._total_events > 0 else "idle",
                total_events=self._total_events,
                events_per_topic=dict(self._events_per_topic),
                events_per_second=per_second,
                last_latency_seconds=self._last_latency,
                mean_latency_seconds=(
                    statistics.mean(self._latencies) if self._latencies else None
                ),
                dropped_events=len(self._bus.failures),
            )

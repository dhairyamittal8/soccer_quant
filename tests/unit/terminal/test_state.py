"""Tests for soccer_quant.terminal.state.TerminalState.

What is under test is the aggregate's own contract: that it reacts to
`Topic.ODDS`/`Topic.RECOMMENDATION` events and nothing else, that every
number it reports is derived from those events (never invented), that
gate/activity-log classification matches `RiskDecision`'s own semantics,
and that the Monte Carlo risk panel only appears once enough live
opportunities exist to compute it. `RecommendationUpdate` is built by hand
here rather than through the real `recommend()` pipeline: that pipeline is
`pipelines.live_pricing`'s and `pipelines.live_loop`'s own test
responsibility (M14 commits 1 and 3), and this suite is about what
`TerminalState` does with an already-priced, already-gated recommendation.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.pipelines.live_loop import LiveTradingLoop, RecommendationUpdate
from soccer_quant.pipelines.live_pricing import BetRecommendation, ModelLineage
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.registry.ports import ModelRegistryEntry
from soccer_quant.risk.gate import FixtureCorrelationLimit, Order, RiskDecision, RiskGate, RiskLimit
from soccer_quant.risk.staking import FractionalKelly
from soccer_quant.streaming.book import LiveOddsBook
from soccer_quant.streaming.events import EventBus, OddsUpdate, Topic
from soccer_quant.terminal.state import _PRICE_HISTORY_LENGTH, FixtureBook, TerminalState

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
FIXTURE = derive_canonical_id(EntityType.FIXTURE, "state-test-1")
BOOKMAKER = "TestBook"
MODEL_VERSION = "model-v1"


def _prediction(
    selection: MatchWinnerSelection, probability: float, *, confidence: float = 0.8
) -> Prediction:
    return Prediction(
        fixture_id=FIXTURE,
        runner=MatchWinnerRunner(selection=selection),
        model_version=MODEL_VERSION,
        prediction_timestamp=BASE,
        predicted_probability=probability,
        confidence=confidence,
        feature_set="elo_ratings",
        feature_set_version="v1",
    )


def _lineage(*, model_version: str = MODEL_VERSION, run_id: str = "run-1") -> ModelLineage:
    return ModelLineage(
        model_version=model_version,
        model_family="test_family",
        experiment_run_id=run_id,
        dataset_version_id="gold-1",
        feature_set_version="v1",
        random_seed=42,
    )


def _recommendation(
    *,
    selection: MatchWinnerSelection = MatchWinnerSelection.HOME,
    price: str = "2.00",
    model_probability: float = 0.60,
    proposed_stake: str = "10",
    approved_stake: str | None = None,
    reason: str | None = None,
    model_version: str = MODEL_VERSION,
    decided_at: datetime = BASE,
    confidence: float = 0.8,
) -> RecommendationUpdate:
    """A hand-assembled `RecommendationUpdate`, with the risk gate's
    disposition controlled directly via `proposed_stake`/`approved_stake`:
    equal (the default) is a full approval, `approved_stake="0"` is a
    veto, and anything strictly between is a shrink -- `RiskDecision`'s
    own `.vetoed`/`.shrunk` properties, exercised rather than re-derived.
    """
    approved = Decimal(approved_stake) if approved_stake is not None else Decimal(proposed_stake)
    decimal_price = Decimal(price)
    prediction = _prediction(selection, model_probability, confidence=confidence)
    order = Order(prediction=prediction, price=decimal_price, stake=Decimal(proposed_stake))
    decision = RiskDecision(order=order, approved_stake=approved, reason=reason)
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
        lineage=_lineage(model_version=model_version),
        decided_at=decided_at,
    )
    return RecommendationUpdate(
        recommendation=recommendation,
        implied_probability=market_probability,
        kelly_fraction=0.1,
    )


def _quote(
    selection: MatchWinnerSelection,
    price: str,
    *,
    observed_at: datetime = BASE,
    bookmaker: str = BOOKMAKER,
) -> OddsQuote:
    return OddsQuote(
        fixture_id=FIXTURE,
        bookmaker=bookmaker,
        runner=MatchWinnerRunner(selection=selection),
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=observed_at,
        ingested_at=observed_at,
        sources=(
            SourceRef(
                provider_id="test",
                provider_native_id=f"{selection.value}-{observed_at.isoformat()}-{price}",
                retrieved_at=observed_at,
            ),
        ),
    )


def _await_risk(state: TerminalState) -> None:
    """Block until the risk executor's in-flight Monte Carlo recompute
    (if any) has landed -- `TerminalState` runs it on its own thread
    precisely so the publishing thread never waits for it (M14 commit 4's
    own manual QA pass), so a test asserting on its *result* has to wait
    on purpose instead."""
    future = state._risk_future
    if future is not None:
        future.result(timeout=5)


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
def state(bus: EventBus) -> TerminalState:
    return TerminalState(
        bus=bus,
        initial_bankroll=Decimal("1000"),
        staking_policy=FractionalKelly(fraction=0.25),
        mc_simulations=50,
        mc_seed=7,
    )


class _StubRegistry:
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


class _StubTracker:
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


def _live_trading_loop(bus: EventBus) -> LiveTradingLoop:
    return LiveTradingLoop(
        bus=bus,
        book=LiveOddsBook(),
        registry=_StubRegistry(
            ModelRegistryEntry(
                model_version=MODEL_VERSION,
                model_family="test_family",
                experiment_run_id="run-1",
                registered_at=BASE - timedelta(days=1),
                artifact_uri="file:///models/run-1.txt",
            )
        ),
        tracker=_StubTracker(
            ExperimentRun(
                run_id="run-1",
                model_family="test_family",
                started_at=BASE - timedelta(days=2),
                finished_at=BASE - timedelta(days=2) + timedelta(minutes=5),
                status=ExperimentStatus.COMPLETED,
                dataset_version_id="gold-1",
                feature_set_version="v1",
                config={},
                random_seed=42,
                metrics={},
            )
        ),
        policy=FractionalKelly(fraction=0.25),
        gate=RiskGate(
            rules=(FixtureCorrelationLimit(limit=RiskLimit(max_fixture_exposure_fraction=0.5)),)
        ),
        bankroll=Decimal("1000"),
    )


class TestOddsUpdates:
    def test_first_arrival_has_no_movement_and_is_recorded_as_changed(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        quote = _quote(MatchWinnerSelection.HOME, "1.80")
        bus.publish(Topic.ODDS, OddsUpdate(quote=quote), occurred_at=quote.observed_at)

        (book,) = state.fixtures()
        assert book.movement(quote.runner) == "·"
        assert book.latest[quote.runner] == Decimal("1.80")
        assert book.update_count == 1

        (tick,) = state.recent_ticks()
        assert tick.changed is True

    def test_price_change_updates_movement_glyph_and_tick_log(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.ODDS,
            OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
            occurred_at=BASE,
        )
        bus.publish(
            Topic.ODDS,
            OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "2.00", observed_at=BASE)),
            occurred_at=BASE,
        )

        (book,) = state.fixtures()
        runner = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
        assert book.previous[runner] == Decimal("1.80")
        assert book.latest[runner] == Decimal("2.00")
        assert book.movement(runner) == "▲"
        assert book.update_count == 2

        ticks = state.recent_ticks()
        assert [t.changed for t in ticks] == [True, True]

    def test_republished_unchanged_price_is_not_a_movement(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        quote = _quote(MatchWinnerSelection.HOME, "1.80")
        bus.publish(Topic.ODDS, OddsUpdate(quote=quote), occurred_at=BASE)
        bus.publish(Topic.ODDS, OddsUpdate(quote=quote), occurred_at=BASE)

        ticks = state.recent_ticks()
        assert [t.changed for t in ticks] == [True, False]

    def test_odds_movement_above_threshold_is_logged(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.ODDS,
            OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
            occurred_at=BASE,
        )
        bus.publish(
            Topic.ODDS,
            OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "2.50")),
            occurred_at=BASE,
        )

        kinds = [entry.kind for entry in state.activity_log()]
        assert "odds_movement" in kinds

    def test_odds_movement_below_threshold_is_not_logged(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.ODDS,
            OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "2.00")),
            occurred_at=BASE,
        )
        bus.publish(
            Topic.ODDS,
            OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "2.001")),
            occurred_at=BASE,
        )

        kinds = [entry.kind for entry in state.activity_log()]
        assert "odds_movement" not in kinds


class TestPriceTrend:
    """`FixtureBook.history`/`.trend()`: the bounded per-runner price
    trail the Live Fixtures sparkline reads (Commit 4)."""

    def test_trend_accumulates_in_arrival_order(self, bus: EventBus, state: TerminalState) -> None:
        for price in ("1.80", "1.85", "1.90"):
            bus.publish(
                Topic.ODDS,
                OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, price)),
                occurred_at=BASE,
            )

        (book,) = state.fixtures()
        runner = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
        assert book.trend(runner) == (Decimal("1.80"), Decimal("1.85"), Decimal("1.90"))

    def test_trend_is_bounded_and_drops_the_oldest(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        for i in range(_PRICE_HISTORY_LENGTH + 10):
            bus.publish(
                Topic.ODDS,
                OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, f"{1.50 + i * 0.01:.2f}")),
                occurred_at=BASE,
            )

        (book,) = state.fixtures()
        runner = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
        trend = book.trend(runner)
        assert len(trend) == _PRICE_HISTORY_LENGTH
        # The oldest ticks fell off the front -- the trail holds the most
        # recent `_PRICE_HISTORY_LENGTH`, not the first ones ever seen.
        assert trend[0] == Decimal("1.60")
        assert trend[-1] == Decimal(f"{1.50 + (_PRICE_HISTORY_LENGTH + 9) * 0.01:.2f}")

    def test_an_unwatched_runner_has_no_trend(self) -> None:
        runner = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
        book = FixtureBook(fixture_id=FIXTURE, market=runner.market, bookmaker=BOOKMAKER)
        assert book.trend(runner) == ()


class TestRecommendations:
    def test_feed_is_newest_first_and_bounded(self, bus: EventBus) -> None:
        bus_state = TerminalState(
            bus=bus,
            initial_bankroll=Decimal("1000"),
            staking_policy=FractionalKelly(fraction=0.25),
            recommendation_feed_limit=3,
        )
        for minute in range(5):
            bus.publish(
                Topic.RECOMMENDATION,
                _recommendation(decided_at=BASE + timedelta(minutes=minute)),
                occurred_at=BASE + timedelta(minutes=minute),
            )

        feed = bus_state.recommendations()
        assert len(feed) == 3
        assert [u.recommendation.decided_at for u in feed] == [
            BASE + timedelta(minutes=4),
            BASE + timedelta(minutes=3),
            BASE + timedelta(minutes=2),
        ]

    def test_fully_approved_recommendation_builds_a_position(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        update = _recommendation(proposed_stake="10", approved_stake="10")
        bus.publish(Topic.RECOMMENDATION, update, occurred_at=BASE)

        portfolio = state.portfolio()
        assert portfolio.open_order_count == 1
        assert portfolio.exposure == Decimal("10")
        assert portfolio.available_bankroll == Decimal("990")
        assert portfolio.realized_pnl is None

        risk = state.risk()
        assert risk.approved_count == 1
        assert risk.vetoed_count == 0
        assert risk.shrunk_count == 0

    def test_vetoed_recommendation_logs_rejection_and_no_position(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        update = _recommendation(
            proposed_stake="10", approved_stake="0", reason="capped by FixtureCorrelationLimit"
        )
        bus.publish(Topic.RECOMMENDATION, update, occurred_at=BASE)

        assert state.portfolio().open_order_count == 0
        risk = state.risk()
        assert risk.vetoed_count == 1
        assert risk.last_gate_reason == "capped by FixtureCorrelationLimit"

        entries = state.activity_log()
        assert any(entry.kind == "gate_rejection" for entry in entries)

    def test_shrunk_recommendation_still_builds_a_position(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        update = _recommendation(
            proposed_stake="20", approved_stake="5", reason="capped by FixtureCorrelationLimit"
        )
        bus.publish(Topic.RECOMMENDATION, update, occurred_at=BASE)

        assert state.portfolio().exposure == Decimal("5")
        risk = state.risk()
        assert risk.shrunk_count == 1
        assert risk.vetoed_count == 0

    def test_stake_change_on_same_selection_is_logged(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(proposed_stake="10", approved_stake="10"),
            occurred_at=BASE,
        )
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(proposed_stake="15", approved_stake="15"),
            occurred_at=BASE + timedelta(minutes=1),
        )

        kinds = [entry.kind for entry in state.activity_log()]
        assert "stake_change" in kinds

    def test_model_version_change_is_logged(self, bus: EventBus, state: TerminalState) -> None:
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(model_version="model-v1"),
            occurred_at=BASE,
        )
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(model_version="model-v2"),
            occurred_at=BASE + timedelta(minutes=1),
        )

        kinds = [entry.kind for entry in state.activity_log()]
        assert "model_update" in kinds

    def test_recommendation_created_is_always_logged(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(proposed_stake="0", approved_stake="0"),
            occurred_at=BASE,
        )
        entries = state.activity_log()
        assert any(entry.kind == "recommendation" and "SKIP" in entry.message for entry in entries)


class TestAvailableBankrollTrend:
    """`TerminalState.available_bankroll_trend()`: `bankroll - exposure`
    sampled once per approved order (Commit 5) -- must always agree with
    `portfolio().available_bankroll`, computed independently."""

    def test_empty_before_any_approved_order(self, state: TerminalState) -> None:
        assert state.available_bankroll_trend() == ()

    def test_one_sample_per_approved_order_and_it_matches_portfolio(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(proposed_stake="10", approved_stake="10"),
            occurred_at=BASE,
        )
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(proposed_stake="15", approved_stake="15"),
            occurred_at=BASE + timedelta(minutes=1),
        )

        trend = state.available_bankroll_trend()
        assert trend == (Decimal("990"), Decimal("975"))
        assert trend[-1] == state.portfolio().available_bankroll

    def test_a_vetoed_recommendation_adds_no_sample(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(proposed_stake="10", approved_stake="0", reason="vetoed"),
            occurred_at=BASE,
        )

        assert state.available_bankroll_trend() == ()


class TestLiveEdges:
    """`TerminalState.live_edges()`: the latest actionable recommendation
    per selection, ranked by expected value descending -- Commit 3's "what
    to look at first" view, distinct from `recommendations()`'s
    chronological history."""

    def test_sorted_by_expected_value_descending(self, bus: EventBus, state: TerminalState) -> None:
        # HOME: EV = 0.60 * 2.00 - 1 = 0.20. DRAW: EV = 0.50 * 3.00 - 1 = 0.50.
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(
                selection=MatchWinnerSelection.HOME, price="2.00", model_probability=0.60
            ),
            occurred_at=BASE,
        )
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(
                selection=MatchWinnerSelection.DRAW, price="3.00", model_probability=0.50
            ),
            occurred_at=BASE,
        )

        edges = state.live_edges()

        assert [edge.runner.selection for edge in edges] == [
            MatchWinnerSelection.DRAW,
            MatchWinnerSelection.HOME,
        ]
        assert edges[0].expected_value > edges[1].expected_value

    def test_a_vetoed_recommendation_is_not_a_live_edge(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(proposed_stake="10", approved_stake="0", reason="vetoed"),
            occurred_at=BASE,
        )

        assert state.live_edges() == ()

    def test_only_the_latest_update_per_selection_is_kept(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(price="2.00", model_probability=0.55),
            occurred_at=BASE,
        )
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(price="2.00", model_probability=0.70),
            occurred_at=BASE + timedelta(minutes=1),
        )

        edges = state.live_edges()

        assert len(edges) == 1
        assert edges[0].expected_value == pytest.approx(0.70 * 2.00 - 1)

    def test_a_selection_that_turns_skip_drops_out(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(proposed_stake="10", approved_stake="10"),
            occurred_at=BASE,
        )
        assert len(state.live_edges()) == 1

        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(proposed_stake="0", approved_stake="0"),
            occurred_at=BASE + timedelta(minutes=1),
        )

        # Still in the chronological feed (both entries), but no longer a
        # live opportunity -- exactly the distinction this view exists for.
        assert len(state.recommendations()) == 2
        assert state.live_edges() == ()


class TestRiskPanel:
    def test_risk_metrics_are_none_below_the_minimum_sample(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(proposed_stake="10", approved_stake="10"),
            occurred_at=BASE,
        )
        risk = state.risk()
        assert risk.sharpe_ratio is None
        assert risk.risk_of_ruin is None
        assert "awaiting" in risk.basis

    def test_risk_metrics_populate_once_minimum_sample_reached(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        for minute, selection in enumerate((MatchWinnerSelection.HOME, MatchWinnerSelection.DRAW)):
            bus.publish(
                Topic.RECOMMENDATION,
                _recommendation(
                    selection=selection,
                    proposed_stake="10",
                    approved_stake="10",
                    decided_at=BASE + timedelta(minutes=minute),
                ),
                occurred_at=BASE + timedelta(minutes=minute),
            )
        _await_risk(state)
        risk = state.risk()
        assert risk.sharpe_ratio is not None
        assert risk.risk_of_ruin is not None
        assert risk.value_at_risk is not None
        assert risk.conditional_value_at_risk is not None
        assert risk.expected_max_drawdown is not None
        assert "Simulated (Monte Carlo" in risk.basis

    def test_negative_ev_recommendation_with_zero_stake_does_not_feed_risk(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(proposed_stake="0", approved_stake="0"),
            occurred_at=BASE,
        )
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(
                selection=MatchWinnerSelection.DRAW, proposed_stake="0", approved_stake="0"
            ),
            occurred_at=BASE,
        )
        # Two recommendations, both un-staked: nothing actionable reached
        # the Monte Carlo simulation.
        assert state.risk().sharpe_ratio is None

    def test_monte_carlo_input_stays_bounded_over_a_long_session(self, bus: EventBus) -> None:
        """Regression test for a throughput collapse found running this
        dashboard against a real replay (M14 commit 4's own manual QA
        pass): an unbounded evaluation list made every Monte Carlo
        recompute more expensive than the last, until a long session's
        replay fell far enough behind that the harness's own timeout cut
        it off mid-stream. `mc_risk_window` bounds the input a rolling
        window regardless of how many actionable recommendations have
        arrived in total.
        """
        window = 50
        terminal_state = TerminalState(
            bus=bus,
            initial_bankroll=Decimal("1000"),
            staking_policy=FractionalKelly(fraction=0.25),
            mc_simulations=20,
            mc_seed=5,
            mc_risk_window=window,
        )
        for minute in range(window * 3):
            bus.publish(
                Topic.RECOMMENDATION,
                _recommendation(
                    proposed_stake="10",
                    approved_stake="10",
                    decided_at=BASE + timedelta(minutes=minute),
                ),
                occurred_at=BASE + timedelta(minutes=minute),
            )

        assert len(terminal_state._evaluations) == window
        _await_risk(terminal_state)
        risk = terminal_state.risk()
        assert risk.sharpe_ratio is not None


class TestSystemHealth:
    def test_counts_events_by_topic_and_reports_dropped(self) -> None:
        published_times = iter(
            [
                BASE,
                BASE + timedelta(seconds=1),
                BASE + timedelta(seconds=2),
            ]
        )
        bus = EventBus(now=lambda: next(published_times))
        terminal_state = TerminalState(
            bus=bus,
            initial_bankroll=Decimal("1000"),
            staking_policy=FractionalKelly(fraction=0.25),
        )

        def _raises(_event: object) -> None:
            raise RuntimeError("boom")

        bus.subscribe(_raises, topics=[Topic.ODDS])

        bus.publish(
            Topic.ODDS,
            OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
            occurred_at=BASE,
        )
        bus.publish(
            Topic.RECOMMENDATION,
            _recommendation(),
            occurred_at=BASE,
        )

        health = terminal_state.system_health()
        assert health.total_events == 2
        assert health.events_per_topic[Topic.ODDS] == 1
        assert health.events_per_topic[Topic.RECOMMENDATION] == 1
        assert health.provider_status == "streaming"
        assert health.dropped_events == 1

    def test_latency_is_processing_time_not_event_age(self) -> None:
        """A replayed feed's `occurred_at` is a historical timestamp,
        months or years behind wall-clock `published_at` -- found running
        this dashboard against a real replay (M14 commit 4's own manual
        QA pass). Latency must therefore measure processing time, not
        `published_at - occurred_at`, or every replayed session reports
        a latency in the months.
        """
        published_at = BASE + timedelta(days=180)
        bus = EventBus(now=lambda: published_at)
        terminal_state = TerminalState(
            bus=bus,
            initial_bankroll=Decimal("1000"),
            staking_policy=FractionalKelly(fraction=0.25),
        )
        bus.publish(
            Topic.ODDS,
            OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
            occurred_at=BASE,
        )
        health = terminal_state.system_health()
        # A large `occurred_at`/`published_at` gap must not leak into the
        # reported latency: real dispatch cost is sub-second, nowhere
        # near the 180-day gap this event carries.
        assert health.last_latency_seconds is not None
        assert 0.0 <= health.last_latency_seconds < 1.0
        assert health.mean_latency_seconds is not None
        assert 0.0 <= health.mean_latency_seconds < 1.0

    def test_idle_before_any_event(self, bus: EventBus, state: TerminalState) -> None:
        health = state.system_health()
        assert health.provider_status == "idle"
        assert health.total_events == 0
        assert health.events_per_second == 0.0


class TestBankrollAndLifecycle:
    def test_bankroll_stays_at_initial_value_without_a_loop(
        self, bus: EventBus, state: TerminalState
    ) -> None:
        bus.publish(
            Topic.ODDS,
            OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
            occurred_at=BASE,
        )
        assert state.portfolio().bankroll == Decimal("1000")

    def test_stop_unsubscribes_from_the_bus(self, bus: EventBus, state: TerminalState) -> None:
        state.stop()
        bus.publish(
            Topic.ODDS,
            OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
            occurred_at=BASE,
        )
        assert state.fixtures() == ()
        assert state.system_health().total_events == 0

    def test_bankroll_tracks_a_given_loop_on_every_event(self, bus: EventBus) -> None:
        loop = _live_trading_loop(bus)
        terminal_state = TerminalState(
            bus=bus,
            initial_bankroll=Decimal("1000"),
            staking_policy=FractionalKelly(fraction=0.25),
            loop=loop,
        )
        loop.update_bankroll(Decimal("1500"))

        bus.publish(
            Topic.ODDS,
            OddsUpdate(quote=_quote(MatchWinnerSelection.HOME, "1.80")),
            occurred_at=BASE,
        )

        assert terminal_state.portfolio().bankroll == Decimal("1500")

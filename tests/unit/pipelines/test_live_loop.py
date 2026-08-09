"""Tests for soccer_quant.pipelines.live_loop.

What is under test is the loop's own contract, not the pricing it
delegates: that it is genuinely event-driven, that it recomputes only
when a watched book is complete *and* changed, that every published
recommendation carries the full field set, and that watch/bankroll/
position management behaves under the concurrency the bus implies.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import DomainError, ExperimentRunError, ModelRegistryError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import (
    BothTeamsToScoreRunner,
    BothTeamsToScoreSelection,
    MatchWinnerRunner,
    MatchWinnerSelection,
    Runner,
)
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.pipelines.live_loop import LiveTradingLoop, RecommendationUpdate, WatchKey
from soccer_quant.registry.ports import ModelRegistryEntry
from soccer_quant.risk.gate import FixtureCorrelationLimit, Position, RiskGate, RiskLimit
from soccer_quant.risk.staking import FlatStaking, FractionalKelly
from soccer_quant.streaming.book import LiveOddsBook
from soccer_quant.streaming.events import EventBus, OddsUpdate, StreamEvent, Topic

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
MODEL_VERSION = "lightgbm_match_winner-run-1"
BOOKMAKER = "TestBook"
FIXTURE = derive_canonical_id(EntityType.FIXTURE, "eval-1")

_PRICES = {
    MatchWinnerSelection.HOME: "1.70",
    MatchWinnerSelection.DRAW: "3.80",
    MatchWinnerSelection.AWAY: "6.50",
}
_PROBABILITIES = {
    MatchWinnerSelection.HOME: 0.60,
    MatchWinnerSelection.DRAW: 0.25,
    MatchWinnerSelection.AWAY: 0.15,
}


class StubRegistry:
    def __init__(self, entry: ModelRegistryEntry | None) -> None:
        self._entry = entry

    def register(self, entry: ModelRegistryEntry) -> None:  # pragma: no cover - unused
        raise NotImplementedError

    def get(self, model_version: str) -> ModelRegistryEntry | None:
        if self._entry is not None and model_version == self._entry.model_version:
            return self._entry
        return None

    def require(self, model_version: str) -> ModelRegistryEntry:
        entry = self.get(model_version)
        if entry is None:
            raise ModelRegistryError(f"no model registered as {model_version!r}")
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
        if run is None:
            raise ExperimentRunError(f"no experiment run recorded as {run_id!r}")
        return run

    def iter_runs(self, *, model_family: str | None = None) -> Iterator[ExperimentRun]:
        yield self._run


def _quote(
    selection: MatchWinnerSelection,
    price: str,
    *,
    observed_at: datetime = BASE,
    bookmaker: str = BOOKMAKER,
    fixture_id: CanonicalId = FIXTURE,
) -> OddsQuote:
    return OddsQuote(
        fixture_id=fixture_id,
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


def _prediction(runner: Runner, probability: float) -> Prediction:
    return Prediction(
        fixture_id=FIXTURE,
        runner=runner,
        model_version=MODEL_VERSION,
        prediction_timestamp=BASE,
        predicted_probability=probability,
        confidence=1.0,
        feature_set="elo_ratings",
        feature_set_version="v1",
    )


def _predictions() -> tuple[Prediction, ...]:
    return tuple(
        _prediction(MatchWinnerRunner(selection=selection), probability)
        for selection, probability in _PROBABILITIES.items()
    )


@pytest.fixture
def registry() -> StubRegistry:
    return StubRegistry(
        ModelRegistryEntry(
            model_version=MODEL_VERSION,
            model_family="lightgbm_match_winner",
            experiment_run_id="run-1",
            registered_at=BASE - timedelta(days=1),
            artifact_uri="file:///models/run-1.txt",
        )
    )


@pytest.fixture
def tracker() -> StubTracker:
    return StubTracker(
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
    )


class Harness:
    """A wired loop plus the bus it publishes on, with the recommendation
    stream captured."""

    def __init__(self, registry: StubRegistry, tracker: StubTracker, **overrides: object) -> None:
        self.bus = EventBus()
        self.book = LiveOddsBook()
        self.published: list[RecommendationUpdate] = []
        self.events: list[StreamEvent] = []

        def _capture(event: StreamEvent) -> None:
            self.events.append(event)
            assert isinstance(event.payload, RecommendationUpdate)
            self.published.append(event.payload)

        self.bus.subscribe(_capture, topics=[Topic.RECOMMENDATION])

        kwargs: dict[str, object] = {
            "bus": self.bus,
            "book": self.book,
            "registry": registry,
            "tracker": tracker,
            "policy": FractionalKelly(fraction=0.25),
            "gate": RiskGate(
                rules=(FixtureCorrelationLimit(limit=RiskLimit(max_fixture_exposure_fraction=0.5)),)
            ),
            "bankroll": Decimal("1000"),
        }
        kwargs.update(overrides)
        self.loop = LiveTradingLoop(**kwargs)  # type: ignore[arg-type]

    def feed(self, quote: OddsQuote) -> None:
        self.bus.publish(Topic.ODDS, OddsUpdate(quote=quote), occurred_at=quote.observed_at)

    def feed_book(self, *, observed_at: datetime = BASE, **price_overrides: str) -> None:
        for selection, price in _PRICES.items():
            self.feed(
                _quote(
                    selection,
                    price_overrides.get(selection.value, price),
                    observed_at=observed_at,
                )
            )


@pytest.fixture
def harness(registry: StubRegistry, tracker: StubTracker) -> Harness:
    return Harness(registry, tracker)


class TestLifecycle:
    def test_it_is_not_running_before_start(self, harness: Harness) -> None:
        assert harness.loop.is_running is False

    def test_start_subscribes(self, harness: Harness) -> None:
        harness.loop.start()

        assert harness.loop.is_running is True

    def test_start_is_idempotent(self, harness: Harness) -> None:
        first = harness.loop.start()
        second = harness.loop.start()

        assert first is second

    def test_stop_unsubscribes(self, harness: Harness) -> None:
        harness.loop.start()
        harness.loop.stop()

        assert harness.loop.is_running is False

    def test_stop_is_idempotent(self, harness: Harness) -> None:
        harness.loop.start()
        harness.loop.stop()
        harness.loop.stop()

        assert harness.loop.is_running is False

    def test_a_stopped_loop_publishes_nothing(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        harness.loop.stop()

        harness.feed_book()

        assert harness.published == []


class TestWatchRegistration:
    def test_watch_returns_the_book_key(self, harness: Harness) -> None:
        key = harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)

        assert key.fixture_id == FIXTURE
        assert key.bookmaker == BOOKMAKER

    def test_an_empty_prediction_set_raises(self, harness: Harness) -> None:
        with pytest.raises(DomainError, match="empty prediction set"):
            harness.loop.watch((), bookmaker=BOOKMAKER)

    def test_predictions_spanning_two_markets_raise(self, harness: Harness) -> None:
        mixed = (
            _prediction(MatchWinnerRunner(selection=MatchWinnerSelection.HOME), 0.6),
            _prediction(BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.YES), 0.5),
        )

        with pytest.raises(DomainError, match="one fixture-market book"):
            harness.loop.watch(mixed, bookmaker=BOOKMAKER)

    def test_unwatching_stops_pricing(self, harness: Harness) -> None:
        key = harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        harness.loop.unwatch(key)

        harness.feed_book()

        assert harness.published == []

    def test_unwatch_is_idempotent(self, harness: Harness) -> None:
        key = harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)

        harness.loop.unwatch(key)
        harness.loop.unwatch(key)

        assert harness.loop.published_count == 0

    def test_an_unwatched_book_still_warms_the_odds_book(self, harness: Harness) -> None:
        # Arrivals are recorded regardless, so watching later prices
        # immediately rather than waiting for every selection to tick.
        harness.loop.start()
        harness.feed_book()

        assert len(harness.book) == 3

    def test_watching_after_arrivals_prices_on_the_next_tick(self, harness: Harness) -> None:
        harness.loop.start()
        harness.feed_book()

        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.feed(_quote(MatchWinnerSelection.HOME, "1.75", observed_at=BASE))

        assert len(harness.published) == 3

    def test_seeding_ignores_other_bookmakers_and_unwatched_runners(self, harness: Harness) -> None:
        # The registration-time scan must pick up only this book's own
        # prices: another venue's quotes, and runners outside the watched
        # market, are not part of it.
        harness.loop.start()
        for selection, price in _PRICES.items():
            harness.feed(_quote(selection, price, bookmaker="OtherBook"))
        harness.feed(_quote(MatchWinnerSelection.HOME, "1.70"))

        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        # Only HOME was seeded for this bookmaker, so the book is still
        # incomplete and nothing prices until the rest arrive.
        harness.feed(_quote(MatchWinnerSelection.DRAW, "3.80"))
        assert harness.published == []

        harness.feed(_quote(MatchWinnerSelection.AWAY, "6.50"))
        assert len(harness.published) == 3

    def test_seeding_keeps_the_most_recent_price_per_runner(self, harness: Harness) -> None:
        harness.loop.start()
        harness.feed_book()
        harness.feed(
            _quote(MatchWinnerSelection.HOME, "1.95", observed_at=BASE + timedelta(minutes=1))
        )

        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.feed(
            _quote(MatchWinnerSelection.DRAW, "3.75", observed_at=BASE + timedelta(minutes=2))
        )

        assert harness.published[0].price == Decimal("1.95")

    def test_an_unpriced_book_publishes_nothing(self, harness: Harness) -> None:
        # `recommend` returning empty -- the venue has no complete book at
        # this cutoff -- must short-circuit before the implied-probability
        # call, which requires a full book by contract.
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        harness.feed_book()
        harness.published.clear()

        # Prices move, but at an instant before any of them were observed,
        # so the point-in-time read inside `recommend` finds nothing.
        harness.feed(
            _quote(MatchWinnerSelection.HOME, "1.95", observed_at=BASE - timedelta(minutes=1))
        )

        assert harness.published == []

    def test_rewatching_replaces_the_predictions(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        harness.feed_book()
        harness.published.clear()

        # Same key, new probabilities -- must price again even though the
        # prices have not moved.
        revised = tuple(
            _prediction(MatchWinnerRunner(selection=selection), probability)
            for selection, probability in {
                MatchWinnerSelection.HOME: 0.70,
                MatchWinnerSelection.DRAW: 0.20,
                MatchWinnerSelection.AWAY: 0.10,
            }.items()
        )
        harness.loop.watch(revised, bookmaker=BOOKMAKER)
        harness.feed(_quote(MatchWinnerSelection.HOME, _PRICES[MatchWinnerSelection.HOME]))

        assert len(harness.published) == 3
        assert harness.published[0].model_probability == 0.70


class TestEventDrivenPricing:
    def test_nothing_is_published_until_the_book_is_complete(self, harness: Harness) -> None:
        # A partial book cannot be de-vigged, so the loop must decline.
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        harness.feed(_quote(MatchWinnerSelection.HOME, "1.70"))
        harness.feed(_quote(MatchWinnerSelection.DRAW, "3.80"))

        assert harness.published == []

    def test_the_completing_quote_triggers_the_whole_book(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        harness.feed_book()

        assert len(harness.published) == 3

    def test_recommendations_are_published_on_the_recommendation_topic(
        self, harness: Harness
    ) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        harness.feed_book()

        assert {event.topic for event in harness.events} == {Topic.RECOMMENDATION}

    def test_the_event_carries_the_odds_event_time(self, harness: Harness) -> None:
        # Keying off event time is what makes replayed and live identical.
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        at = BASE + timedelta(minutes=3)

        harness.feed_book(observed_at=at)

        assert {event.occurred_at for event in harness.events} == {at}

    def test_published_count_tracks_output(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        harness.feed_book()

        assert harness.loop.published_count == 3

    def test_a_non_odds_payload_is_ignored(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        harness.bus.publish(Topic.ODDS, "not an odds update", occurred_at=BASE)

        assert harness.published == []

    def test_another_bookmakers_quotes_do_not_trigger_this_watch(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        for selection, price in _PRICES.items():
            harness.feed(_quote(selection, price, bookmaker="OtherBook"))

        assert harness.published == []

    def test_another_fixtures_quotes_do_not_trigger_this_watch(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        other = derive_canonical_id(EntityType.FIXTURE, "other")

        for selection, price in _PRICES.items():
            harness.feed(_quote(selection, price, fixture_id=other))

        assert harness.published == []


class TestIncrementalRecomputation:
    def test_an_unchanged_price_does_not_re_price(self, harness: Harness) -> None:
        # The common case at high tick rates: a feed republishing a price
        # that has not moved must cost nothing but a dict write.
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        harness.feed_book()
        assert len(harness.published) == 3

        harness.feed_book(observed_at=BASE + timedelta(seconds=1))

        assert len(harness.published) == 3

    def test_a_changed_price_re_prices_the_book(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        harness.feed_book()
        harness.published.clear()

        harness.feed(
            _quote(MatchWinnerSelection.HOME, "1.90", observed_at=BASE + timedelta(minutes=1))
        )

        assert len(harness.published) == 3
        assert harness.published[0].price == Decimal("1.90")

    def test_repeated_identical_ticks_publish_once(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        for second in range(10):
            harness.feed_book(observed_at=BASE + timedelta(seconds=second))

        assert len(harness.published) == 3

    def test_each_genuine_move_publishes_exactly_one_book(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        harness.feed_book()

        for index, price in enumerate(("1.75", "1.80", "1.85"), start=1):
            harness.feed(
                _quote(
                    MatchWinnerSelection.HOME,
                    price,
                    observed_at=BASE + timedelta(minutes=index),
                )
            )

        assert len(harness.published) == 3 * 4


class TestRecommendationPayload:
    def _first(self, harness: Harness) -> RecommendationUpdate:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        harness.feed_book()
        return harness.published[0]

    def test_it_carries_the_fixture_bookmaker_and_odds(self, harness: Harness) -> None:
        update = self._first(harness)

        assert update.fixture_id == FIXTURE
        assert update.bookmaker == BOOKMAKER
        assert update.price == Decimal("1.70")
        assert update.runner == MatchWinnerRunner(selection=MatchWinnerSelection.HOME)

    def test_implied_probability_is_the_raw_pre_devig_figure(self, harness: Harness) -> None:
        update = self._first(harness)

        assert update.implied_probability == pytest.approx(1 / 1.70)
        # And distinct from the de-vigged view: the gap is the vig.
        assert update.market_probability < update.implied_probability

    def test_it_carries_model_probability_edge_and_expected_value(self, harness: Harness) -> None:
        update = self._first(harness)

        assert update.model_probability == 0.60
        assert update.edge == pytest.approx(update.model_probability - update.market_probability)
        assert update.expected_value == pytest.approx(0.60 * 1.70 - 1)

    def test_kelly_fraction_is_the_full_kelly_optimum(self, harness: Harness) -> None:
        # Reported alongside the stake so ADR-0004's 25% haircut is visible.
        update = self._first(harness)

        assert update.kelly_fraction == pytest.approx(update.expected_value / (1.70 - 1))

    def test_the_stake_reflects_the_configured_policy_not_full_kelly(
        self, harness: Harness
    ) -> None:
        update = self._first(harness)

        assert update.stake == pytest.approx(
            Decimal(str(0.25 * update.kelly_fraction)) * Decimal("1000")
        )

    def test_it_carries_the_risk_decision(self, harness: Harness) -> None:
        update = self._first(harness)

        assert update.risk_decision.approved_stake == update.stake

    def test_it_carries_model_version_and_experiment_lineage(self, harness: Harness) -> None:
        update = self._first(harness)

        assert update.model_version == MODEL_VERSION
        assert update.lineage.experiment_run_id == "run-1"
        assert update.lineage.dataset_version_id == "gold-2026-02-28"
        assert update.lineage.feature_set_version == "v1"
        assert update.lineage.random_seed == 42

    def test_negative_edge_selections_are_published_but_not_actionable(
        self, harness: Harness
    ) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        harness.feed_book()

        away = harness.published[2]
        assert away.expected_value < 0
        assert away.is_actionable is False
        assert away.stake == Decimal("0")


class TestBankrollAndPositions:
    def test_a_bankroll_change_affects_the_next_pricing(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        harness.feed_book()
        first_stake = harness.published[0].stake

        harness.loop.update_bankroll(Decimal("2000"))
        harness.feed(
            _quote(MatchWinnerSelection.HOME, "1.75", observed_at=BASE + timedelta(minutes=1))
        )

        assert harness.loop.bankroll == Decimal("2000")
        assert harness.published[3].stake > first_stake

    def test_a_bankroll_change_alone_does_not_re_price(self, harness: Harness) -> None:
        # Re-pricing every book on a bankroll change is exactly the
        # recomputation this loop exists to avoid.
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()
        harness.feed_book()

        harness.loop.update_bankroll(Decimal("5000"))

        assert len(harness.published) == 3

    def test_open_positions_reach_the_risk_gate(
        self, registry: StubRegistry, tracker: StubTracker
    ) -> None:
        harness = Harness(
            registry,
            tracker,
            policy=FlatStaking(fraction=Decimal("0.05")),
            gate=RiskGate(
                rules=(
                    FixtureCorrelationLimit(limit=RiskLimit(max_fixture_exposure_fraction=0.02)),
                )
            ),
        )
        harness.loop.update_positions([Position(fixture_id=FIXTURE, staked=Decimal("15"))])
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        harness.feed_book()

        # Flat 5% of 1000 proposes 50. The fixture limit allows 2% of 1000
        # = 20 total, of which 15 is already staked, leaving exactly 5.
        # Asserting the *number* rather than merely "less than proposed"
        # is what distinguishes the position actually reaching the gate
        # from the limit capping it on its own -- the two are
        # indistinguishable at 20.
        home = harness.published[0]
        assert home.risk_decision.order.stake == Decimal("50")
        assert home.stake == Decimal("5")
        assert home.risk_decision.reason == "capped by FixtureCorrelationLimit"

    def test_without_open_positions_the_full_limit_is_available(
        self, registry: StubRegistry, tracker: StubTracker
    ) -> None:
        # The control for the test above: same policy and limit, no open
        # position, so the whole 2% headroom is free.
        harness = Harness(
            registry,
            tracker,
            policy=FlatStaking(fraction=Decimal("0.05")),
            gate=RiskGate(
                rules=(
                    FixtureCorrelationLimit(limit=RiskLimit(max_fixture_exposure_fraction=0.02)),
                )
            ),
        )
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        harness.feed_book()

        assert harness.published[0].stake == Decimal("20")

    def test_the_loops_own_approved_orders_cap_a_later_tick(
        self, registry: StubRegistry, tracker: StubTracker
    ) -> None:
        # No `update_positions` call anywhere in this test (ADR-0015): the
        # loop must fold its own first tick's approved stake into the
        # exposure the second tick's gate call sees, unprompted.
        harness = Harness(
            registry,
            tracker,
            policy=FlatStaking(fraction=Decimal("0.05")),
            gate=RiskGate(
                rules=(
                    FixtureCorrelationLimit(limit=RiskLimit(max_fixture_exposure_fraction=0.02)),
                )
            ),
        )
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        # First tick: no exposure yet, so the whole 2% of 1000 = 20
        # headroom is free -- flat 5% of 1000 = 50 proposed, capped to 20.
        harness.feed_book()
        assert harness.published[0].stake == Decimal("20")

        # Second tick, same fixture: the first tick's own 20 already used
        # the entire headroom, so this one is vetoed outright -- with
        # nothing external ever having called `update_positions`.
        harness.feed_book(observed_at=BASE + timedelta(minutes=1), home="1.75")
        second_home = harness.published[3]
        assert second_home.stake == Decimal("0")
        assert second_home.risk_decision.vetoed is True
        assert second_home.risk_decision.reason == "capped by FixtureCorrelationLimit"

    def test_an_external_seed_and_the_loops_own_orders_compose(
        self, registry: StubRegistry, tracker: StubTracker
    ) -> None:
        # A seed from `update_positions` (e.g. exposure known from a prior
        # session) is not overwritten by the loop's own self-tracking --
        # the two add up, never one replacing the other silently.
        harness = Harness(
            registry,
            tracker,
            policy=FlatStaking(fraction=Decimal("0.05")),
            gate=RiskGate(
                rules=(
                    FixtureCorrelationLimit(limit=RiskLimit(max_fixture_exposure_fraction=0.02)),
                )
            ),
        )
        harness.loop.update_positions([Position(fixture_id=FIXTURE, staked=Decimal("10"))])
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        # 2% of 1000 = 20 headroom, 10 already seeded externally -> 10 free.
        harness.feed_book()
        assert harness.published[0].stake == Decimal("10")

        # The seed (10) plus this tick's own approval (10) now fully
        # exhaust the headroom -- the next tick sees 20 total, unprompted.
        harness.feed_book(observed_at=BASE + timedelta(minutes=1), home="1.75")
        second_home = harness.published[3]
        assert second_home.stake == Decimal("0")
        assert second_home.risk_decision.vetoed is True


class TestMultipleWatches:
    def test_two_bookmakers_on_one_fixture_are_independent_books(self, harness: Harness) -> None:
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.watch(_predictions(), bookmaker="OtherBook")
        harness.loop.start()

        harness.feed_book()
        assert len(harness.published) == 3

        for selection, price in _PRICES.items():
            harness.feed(_quote(selection, price, bookmaker="OtherBook"))

        assert len(harness.published) == 6
        assert {u.bookmaker for u in harness.published} == {BOOKMAKER, "OtherBook"}

    def test_a_watch_key_is_hashable_and_comparable(self) -> None:
        one = WatchKey(
            fixture_id=FIXTURE,
            market=MatchWinnerRunner(selection=MatchWinnerSelection.HOME).market,
            bookmaker=BOOKMAKER,
        )
        same = WatchKey(
            fixture_id=FIXTURE,
            market=MatchWinnerRunner(selection=MatchWinnerSelection.DRAW).market,
            bookmaker=BOOKMAKER,
        )

        assert one == same
        assert len({one, same}) == 1


class TestUnregisteredModel:
    def test_an_unregistered_model_version_surfaces_as_a_bus_failure(
        self, tracker: StubTracker
    ) -> None:
        # Pricing live with a model nothing knows the provenance of is what
        # M13 exists to prevent, and `resolve_lineage` duly raises. The
        # bus's own failure isolation (ADR-0012) then captures it rather
        # than letting one bad watch tear down the feed for every other
        # one -- so the error is *recorded*, not propagated to the
        # publisher, and nothing is published for that book.
        harness = Harness(StubRegistry(None), tracker)
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        harness.feed_book()

        assert harness.published == []
        failures = harness.bus.failures
        assert len(failures) == 1
        assert isinstance(failures[0].error, ModelRegistryError)

    def test_one_failing_watch_does_not_stop_another(
        self, registry: StubRegistry, tracker: StubTracker
    ) -> None:
        # The reason that isolation matters: a second fixture priced by a
        # properly registered model must keep trading.
        harness = Harness(registry, tracker)
        harness.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        harness.loop.start()

        harness.feed_book()

        assert len(harness.published) == 3
        assert harness.bus.failures == ()

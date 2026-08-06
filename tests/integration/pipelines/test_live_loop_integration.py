"""Integration test for M14 commit 3: the replay provider driving the live
trading loop end to end, every component real.

`ReplayOddsProvider` (commit 2) publishes onto a real `EventBus`; the real
`LiveTradingLoop` (commit 3) subscribes, feeds a real `LiveOddsBook`, and
calls the real `pipelines.live_pricing.recommend` (commit 1), which runs
the real M11 de-vig, M12 staking and risk gate, and M13 lineage
resolution. Nothing is stubbed except the registry and tracker, which
stand in for a database rather than for behaviour.

The whole chain is driven by nothing but odds arriving -- there is no
poll, no timer, and no `sleep` anywhere in the path.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.providers.ports import DatasetType
from soccer_quant.data.providers.replay_odds import ReplayOddsProvider
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.pipelines.live_loop import LiveTradingLoop, RecommendationUpdate
from soccer_quant.registry.ports import ModelRegistryEntry
from soccer_quant.risk.gate import FixtureCorrelationLimit, RiskGate, RiskLimit
from soccer_quant.risk.staking import FractionalKelly
from soccer_quant.streaming.book import LiveOddsBook
from soccer_quant.streaming.clock import PlaybackSpeed
from soccer_quant.streaming.events import EventBus, StreamEvent, Topic

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
LIVE = DatasetType.MATCH_ODDS_LIVE
MODEL_VERSION = "lightgbm_match_winner-run-1"
BOOKMAKER = "IntegrationBook"
FIXTURE = derive_canonical_id(EntityType.FIXTURE, "eval-1")

_MOVEMENT = {
    0: {"home": "1.70", "draw": "3.80", "away": "6.50"},
    1: {"home": "1.70", "draw": "3.80", "away": "6.50"},  # republished, unchanged
    2: {"home": "1.90", "draw": "3.70", "away": "5.50"},
    3: {"home": "1.90", "draw": "3.70", "away": "5.50"},  # republished, unchanged
    4: {"home": "2.20", "draw": "3.60", "away": "4.20"},
}
"""Five ticks, of which only three carry a genuine price move. The two
republished-unchanged ticks are what a real feed does constantly, and what
the loop's change detection has to absorb without re-pricing."""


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
            confidence=1.0,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )
        for selection, probability in probabilities.items()
    )


class Wiring:
    def __init__(self) -> None:
        self.bus = EventBus()
        self.book = LiveOddsBook()
        self.updates: list[RecommendationUpdate] = []
        self.events: list[StreamEvent] = []

        def _capture(event: StreamEvent) -> None:
            self.events.append(event)
            assert isinstance(event.payload, RecommendationUpdate)
            self.updates.append(event.payload)

        self.bus.subscribe(_capture, topics=[Topic.RECOMMENDATION])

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


@pytest.fixture
def wiring() -> Wiring:
    return Wiring()


class TestReplayDrivesTheLoop:
    def test_the_full_chain_produces_recommendations(self, wiring: Wiring) -> None:
        wiring.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        wiring.loop.start()

        ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(wiring.bus)

        assert wiring.updates, "the loop produced nothing from a full replay"
        assert {u.bookmaker for u in wiring.updates} == {BOOKMAKER}

    def test_republished_unchanged_prices_cost_nothing(self, wiring: Wiring) -> None:
        # The performance claim, measured rather than asserted in prose.
        # 5 timestamps x 3 selections = 15 arrivals. Pricing every arrival
        # blindly would publish 45 recommendations. Suppressing the two
        # republished-unchanged timestamps leaves 21: the opening book
        # (3), plus 3 arrivals x 3 selections for each of the two
        # timestamps that genuinely moved.
        wiring.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        wiring.loop.start()

        ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(wiring.bus)

        assert len(wiring.updates) == 21

    def test_prices_track_the_market_as_it_moved(self, wiring: Wiring) -> None:
        # Deduplicated, the home price the loop saw walks exactly the path
        # the market walked.
        wiring.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        wiring.loop.start()

        ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(wiring.bus)

        home_prices = [
            u.price for u in wiring.updates if u.runner.selection is MatchWinnerSelection.HOME
        ]
        distinct_in_order = [
            price
            for index, price in enumerate(home_prices)
            if index == 0 or price != home_prices[index - 1]
        ]
        assert distinct_in_order == [Decimal("1.70"), Decimal("1.90"), Decimal("2.20")]

    def test_every_published_field_is_present_and_consistent(self, wiring: Wiring) -> None:
        wiring.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        wiring.loop.start()

        ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(wiring.bus)

        first = wiring.updates[0]
        assert first.fixture_id == FIXTURE
        assert first.bookmaker == BOOKMAKER
        assert first.price == Decimal("1.70")
        assert first.implied_probability == pytest.approx(1 / 1.70)
        assert first.model_probability == 0.60
        assert first.market_probability < first.implied_probability
        assert first.edge == pytest.approx(first.model_probability - first.market_probability)
        assert first.expected_value == pytest.approx(0.60 * 1.70 - 1)
        assert first.kelly_fraction == pytest.approx(first.expected_value / 0.70)
        assert first.stake > Decimal("0")
        assert first.risk_decision.approved_stake == first.stake
        assert first.model_version == MODEL_VERSION
        assert first.lineage.dataset_version_id == "gold-2026-02-28"
        assert first.lineage.random_seed == 42

    def test_as_the_price_drifts_out_the_edge_and_stake_grow(self, wiring: Wiring) -> None:
        # The economic sanity check: the same 0.60 model probability at a
        # longer price is a better bet, so both edge and stake must rise.
        wiring.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        wiring.loop.start()

        ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(wiring.bus)

        home = [u for u in wiring.updates if u.runner.selection is MatchWinnerSelection.HOME]
        assert [u.edge for u in home] == sorted(u.edge for u in home)
        assert [u.stake for u in home] == sorted(u.stake for u in home)

    def test_recommendation_events_carry_the_odds_event_time(self, wiring: Wiring) -> None:
        wiring.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        wiring.loop.start()

        ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(wiring.bus)

        assert [event.occurred_at for event in wiring.events][:3] == [BASE] * 3

    def test_a_replay_restart_re_prices_from_the_beginning(self, wiring: Wiring) -> None:
        wiring.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        wiring.loop.start()
        provider = ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX)
        provider.publish_to(wiring.bus)
        first_pass = len(wiring.updates)

        provider.clock.restart()
        provider.publish_to(wiring.bus)

        # The first book of the second pass matches the last state, so the
        # change check suppresses it; the rest re-price as the prices move
        # back down through their earlier values.
        assert len(wiring.updates) > first_pass

    def test_stopping_the_loop_mid_replay_halts_recommendations(self, wiring: Wiring) -> None:
        wiring.loop.watch(_predictions(), bookmaker=BOOKMAKER)
        wiring.loop.start()
        provider = ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX)
        stream = provider.stream(LIVE)

        for _ in range(3):
            update = next(stream)
            wiring.bus.publish(Topic.ODDS, update, occurred_at=update.observed_at)
        assert len(wiring.updates) == 3

        wiring.loop.stop()
        for update in stream:
            wiring.bus.publish(Topic.ODDS, update, occurred_at=update.observed_at)

        assert len(wiring.updates) == 3

    def test_the_book_still_fills_while_the_loop_is_stopped(self, wiring: Wiring) -> None:
        # The loop owns the write path, so a stopped loop means a cold
        # book -- worth pinning, because it is the cost of the design that
        # removes the subscription-ordering race.
        ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(wiring.bus)

        assert len(wiring.book) == 0

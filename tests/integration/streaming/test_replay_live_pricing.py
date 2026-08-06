"""Integration test for M14 commit 2: the replay stream driving Commit 1's
live pricing loop, with nothing between them adapted for the occasion.

The claim under test is the one the whole design rests on -- that a
consumer cannot tell a replay from a live feed. So the loop here is the
real `pipelines.live_pricing.recommend`, called unchanged, reading a real
`LiveOddsBook` fed by the real `EventBus` from the real
`ReplayOddsProvider`. No stubbed repository, no test-only shim.

Also covers `LiveOddsBook`'s own contract, since the book only means
anything in the presence of a stream to fill it.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.providers.ports import DatasetType
from soccer_quant.data.providers.replay_odds import ReplayOddsProvider
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.pipelines.live_pricing import BetRecommendation, recommend
from soccer_quant.registry.ports import ModelRegistryEntry
from soccer_quant.risk.gate import FixtureCorrelationLimit, RiskGate, RiskLimit
from soccer_quant.risk.staking import FractionalKelly
from soccer_quant.streaming.book import LiveOddsBook
from soccer_quant.streaming.clock import PlaybackSpeed
from soccer_quant.streaming.events import EventBus, OddsUpdate, Topic

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
LIVE = DatasetType.MATCH_ODDS_LIVE
MODEL_VERSION = "lightgbm_match_winner-run-1"
BOOKMAKER = "TestBook"
FIXTURE = derive_canonical_id(EntityType.FIXTURE, "eval-1")

_DRIFTING_BOOK = {
    0: {"home": "1.70", "draw": "3.80", "away": "6.50"},
    5: {"home": "1.90", "draw": "3.70", "away": "5.50"},
    10: {"home": "2.20", "draw": "3.60", "away": "4.20"},
}
"""Three snapshots of one book, the home price drifting out over ten
minutes -- so a recommendation priced at minute 0 differs from one priced
at minute 10, which is what makes "priced at the replay position" a
testable claim rather than a slogan."""


class InMemoryExperimentTracker:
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


class InMemoryModelRegistry:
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


def _quote(selection: MatchWinnerSelection, price: str, minute: int) -> OddsQuote:
    at = BASE + timedelta(minutes=minute)
    return OddsQuote(
        fixture_id=FIXTURE,
        bookmaker=BOOKMAKER,
        runner=MatchWinnerRunner(selection=selection),
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=at,
        # Deliberately much later than observed_at, exactly as a season
        # CSV's real ingestion is: this is the provenance that would hide
        # every quote if `known_at` filtered against it (ADR-0012).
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
    for minute, prices in _DRIFTING_BOOK.items():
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


@pytest.fixture
def registry() -> InMemoryModelRegistry:
    return InMemoryModelRegistry(
        ModelRegistryEntry(
            model_version=MODEL_VERSION,
            model_family="lightgbm_match_winner",
            experiment_run_id="run-1",
            registered_at=BASE - timedelta(days=1),
            artifact_uri="file:///models/run-1.txt",
        )
    )


@pytest.fixture
def tracker() -> InMemoryExperimentTracker:
    return InMemoryExperimentTracker(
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


@pytest.fixture
def gate() -> RiskGate:
    return RiskGate(
        rules=(FixtureCorrelationLimit(limit=RiskLimit(max_fixture_exposure_fraction=0.5)),)
    )


class TestLiveOddsBook:
    def test_a_streamed_quote_becomes_visible_at_its_event_time(self) -> None:
        # The core of ADR-0012's arrival-time decision: the quote's own
        # ingested_at is months later, and filtering on it would hide
        # everything at the replay position.
        book = LiveOddsBook()
        bus = EventBus()
        book.subscribe_to(bus)
        quote = _quote(MatchWinnerSelection.HOME, "1.70", 0)

        bus.publish(Topic.ODDS, OddsUpdate(quote=quote), occurred_at=quote.observed_at)

        assert list(book.iter_records(known_at=BASE)) == [quote]

    def test_a_quote_is_invisible_before_it_arrived(self) -> None:
        book = LiveOddsBook()
        bus = EventBus()
        book.subscribe_to(bus)
        quote = _quote(MatchWinnerSelection.HOME, "1.70", 5)

        bus.publish(Topic.ODDS, OddsUpdate(quote=quote), occurred_at=quote.observed_at)

        assert list(book.iter_records(known_at=BASE)) == []

    def test_the_record_itself_is_never_modified(self) -> None:
        book = LiveOddsBook()
        quote = _quote(MatchWinnerSelection.HOME, "1.70", 0)

        book.record_arrival(quote, known_from=BASE)

        stored = next(iter(book.iter_records()))
        assert stored.ingested_at == datetime(2026, 8, 1, tzinfo=UTC)
        assert stored is quote

    def test_it_yields_one_record_per_identity(self) -> None:
        book = LiveOddsBook()
        quote = _quote(MatchWinnerSelection.HOME, "1.70", 0)
        book.record_arrival(quote, known_from=BASE)
        book.record_arrival(quote, known_from=BASE + timedelta(minutes=1))

        assert len(list(book.iter_records())) == 1

    def test_get_and_require_respect_the_cutoff(self) -> None:
        book = LiveOddsBook()
        quote = _quote(MatchWinnerSelection.HOME, "1.70", 5)
        book.record_arrival(quote, known_from=quote.observed_at)

        assert book.get(quote.canonical_id, known_at=BASE) is None
        assert book.get(quote.canonical_id, known_at=quote.observed_at) == quote
        assert book.require(quote.canonical_id) == quote

    def test_require_raises_for_an_unknown_id(self) -> None:
        with pytest.raises(RecordNotFoundError):
            LiveOddsBook().require(CanonicalId("missing"))

    def test_direct_writes_are_refused(self) -> None:
        # Keeping the stream the only entry point is what makes
        # known_from mean what it claims.
        with pytest.raises(NotImplementedError, match="fed by the event stream"):
            LiveOddsBook().add_all([_quote(MatchWinnerSelection.HOME, "1.70", 0)])

    def test_it_counts_arrivals(self) -> None:
        book = LiveOddsBook()
        book.record_arrival(_quote(MatchWinnerSelection.HOME, "1.70", 0), known_from=BASE)

        assert len(book) == 1


class TestReplayDrivesTheLivePricingLoop:
    def _price_at(
        self,
        book: LiveOddsBook,
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
        as_of: datetime,
    ) -> tuple[BetRecommendation, ...]:
        return recommend(
            _predictions(),
            odds=book,
            registry=registry,
            tracker=tracker,
            policy=FractionalKelly(fraction=0.25),
            gate=gate,
            bankroll=Decimal("1000"),
            bookmaker=BOOKMAKER,
            as_of=as_of,
        )

    def test_the_loop_prices_the_book_as_it_stood_at_the_replay_position(
        self,
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        book = LiveOddsBook()
        bus = EventBus()
        book.subscribe_to(bus)
        provider = ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX)

        priced_at: dict[int, Decimal] = {}
        for update in provider.stream(LIVE):
            bus.publish(Topic.ODDS, update, occurred_at=update.observed_at)
            recommendations = self._price_at(book, registry, tracker, gate, update.observed_at)
            if recommendations:
                priced_at[int((update.observed_at - BASE).total_seconds() // 60)] = recommendations[
                    0
                ].evaluation.price

        # The home price the loop saw at each replay position is exactly
        # the one the book carried then -- it drifted, and the loop tracked it.
        assert priced_at[0] == Decimal("1.70")
        assert priced_at[5] == Decimal("1.90")
        assert priced_at[10] == Decimal("2.20")

    def test_no_recommendation_is_produced_before_a_complete_book_arrives(
        self,
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        # A partial book cannot be de-vigged, so the loop must decline to
        # price until all three prices are in.
        book = LiveOddsBook()
        bus = EventBus()
        book.subscribe_to(bus)
        provider = ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX)
        stream = provider.stream(LIVE)

        first = next(stream)
        bus.publish(Topic.ODDS, first, occurred_at=first.observed_at)

        assert self._price_at(book, registry, tracker, gate, first.observed_at) == ()

    def test_the_recommendation_carries_lineage_through_the_stream(
        self,
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        # Streaming changed nothing about M13's lineage guarantee.
        book = LiveOddsBook()
        bus = EventBus()
        book.subscribe_to(bus)
        ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(bus)

        recommendations = self._price_at(
            book, registry, tracker, gate, BASE + timedelta(minutes=10)
        )

        assert recommendations[0].lineage.dataset_version_id == "gold-2026-02-28"
        assert recommendations[0].lineage.random_seed == 42

    def test_the_loop_never_sees_an_observation_from_the_future(
        self,
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        # The no-lookahead guarantee §8.1 puts on the feature store and
        # backtest, holding on the live path too.
        book = LiveOddsBook()
        bus = EventBus()
        book.subscribe_to(bus)
        provider = ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX)

        for update in provider.stream(LIVE):
            bus.publish(Topic.ODDS, update, occurred_at=update.observed_at)
            visible = list(book.iter_records(known_at=update.observed_at))
            assert all(quote.observed_at <= update.observed_at for quote in visible)

    def test_a_full_replay_and_a_direct_repository_agree(
        self,
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        # Replay is indistinguishable from having had the data all along:
        # priced at the final position, the streamed book gives the same
        # answer as one built by recording every arrival directly.
        streamed = LiveOddsBook()
        bus = EventBus()
        streamed.subscribe_to(bus)
        ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX).publish_to(bus)

        direct = LiveOddsBook()
        for quote in _history():
            direct.record_arrival(quote, known_from=quote.observed_at)

        final = BASE + timedelta(minutes=10)
        from_stream = self._price_at(streamed, registry, tracker, gate, final)
        from_direct = self._price_at(direct, registry, tracker, gate, final)

        assert [r.evaluation for r in from_stream] == [r.evaluation for r in from_direct]
        assert [r.recommended_stake for r in from_stream] == [
            r.recommended_stake for r in from_direct
        ]

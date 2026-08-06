"""Tests for soccer_quant.data.providers.replay_odds.

The three claims the replay provider has to earn: exact timestamp
ordering, never emitting an observation ahead of the clock, and full
determinism across speeds and repeat runs. Plus the controls behaving
mid-stream, which is what separates a replay from a plain iterator.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import ProviderUnavailableError
from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.data.providers.ports import (
    ComplianceFlag,
    DatasetType,
    ProviderTier,
    UpdatePattern,
)
from soccer_quant.data.providers.replay_odds import PROVIDER_ID, ReplayOddsProvider
from soccer_quant.data.providers.streaming import StreamingDataProvider
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.streaming.clock import ClockState, PlaybackSpeed, ReplayClock
from soccer_quant.streaming.events import EventBus, StreamEvent, Topic

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
LIVE = DatasetType.MATCH_ODDS_LIVE

_SELECTIONS = {
    MatchWinnerSelection.HOME: "1.70",
    MatchWinnerSelection.DRAW: "3.80",
    MatchWinnerSelection.AWAY: "6.50",
}


def _quote(
    selection: MatchWinnerSelection,
    price: str,
    observed_at: datetime,
    *,
    fixture: str = "eval-1",
) -> OddsQuote:
    return OddsQuote(
        fixture_id=derive_canonical_id(EntityType.FIXTURE, fixture),
        bookmaker="TestBook",
        runner=MatchWinnerRunner(selection=selection),
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=observed_at,
        ingested_at=observed_at,
        sources=(
            SourceRef(
                provider_id="test",
                provider_native_id=f"{selection.value}-{observed_at.isoformat()}",
                retrieved_at=observed_at,
            ),
        ),
    )


def _book_at(minute: int) -> list[OddsQuote]:
    """A complete three-price book, all sharing one observed_at."""
    at = BASE + timedelta(minutes=minute)
    return [_quote(selection, price, at) for selection, price in _SELECTIONS.items()]


def _history() -> list[OddsQuote]:
    """Three books, at minutes 0, 5 and 10."""
    return [*_book_at(0), *_book_at(5), *_book_at(10)]


class NoSleep:
    def __call__(self, seconds: float) -> None:
        return None


class TestProviderIdentity:
    def test_it_satisfies_the_streaming_port(self) -> None:
        assert isinstance(ReplayOddsProvider(_history()), StreamingDataProvider)

    def test_it_declares_live_odds(self) -> None:
        provider = ReplayOddsProvider(_history())

        assert provider.streamed_datasets == frozenset({LIVE})
        assert provider.provider_id == PROVIDER_ID

    def test_it_declares_the_event_stream_update_pattern(self) -> None:
        # Every observation is a distinct fact, not a revision of an
        # earlier one -- what UpdatePattern.EVENT_STREAM means.
        assert ReplayOddsProvider(_history()).update_pattern(LIVE) is UpdatePattern.EVENT_STREAM

    def test_it_is_free_and_compliance_clear(self) -> None:
        provider = ReplayOddsProvider(_history())

        assert provider.tier is ProviderTier.FREE
        assert provider.compliance_flag is ComplianceFlag.CLEAR

    def test_an_unsupported_dataset_is_refused(self) -> None:
        provider = ReplayOddsProvider(_history())

        with pytest.raises(ProviderUnavailableError, match="does not stream"):
            list(provider.stream(DatasetType.FIXTURES))

    def test_update_pattern_refuses_an_unsupported_dataset(self) -> None:
        with pytest.raises(ProviderUnavailableError):
            ReplayOddsProvider(_history()).update_pattern(DatasetType.WEATHER)


class TestEmptyReplay:
    def test_it_constructs_and_yields_nothing(self) -> None:
        provider = ReplayOddsProvider([])

        assert provider.quote_count == 0
        assert list(provider.stream(LIVE)) == []

    def test_its_clock_is_still_usable(self) -> None:
        # A caller may wire controls up before any data arrives.
        assert ReplayOddsProvider([]).clock.state is ClockState.IDLE


class TestOrdering:
    def test_every_quote_is_emitted_once_in_event_time_order(self) -> None:
        provider = ReplayOddsProvider(_history())

        updates = list(provider.stream(LIVE))

        assert len(updates) == 9
        times = [update.observed_at for update in updates]
        assert times == sorted(times)

    def test_input_order_does_not_affect_output_order(self) -> None:
        forward = ReplayOddsProvider(_history())
        reversed_input = ReplayOddsProvider(list(reversed(_history())))

        assert [u.quote.canonical_id for u in forward.stream(LIVE)] == [
            u.quote.canonical_id for u in reversed_input.stream(LIVE)
        ]

    def test_a_whole_book_arrives_together(self) -> None:
        # Three prices sharing one timestamp must not cost three ticks:
        # the loop prices a complete book or none.
        provider = ReplayOddsProvider(_history())

        updates = list(provider.stream(LIVE))

        assert len({u.observed_at for u in updates[:3]}) == 1


class TestNeverEmitsFutureObservations:
    def test_the_clock_is_never_behind_an_emitted_quote(self) -> None:
        provider = ReplayOddsProvider(_history())

        for update in provider.stream(LIVE):
            assert provider.clock.position >= update.observed_at

    def test_nothing_beyond_the_paused_position_is_emitted(self) -> None:
        provider = ReplayOddsProvider(_history(), speed=PlaybackSpeed.MAX)
        stream = provider.stream(LIVE)

        first_book = [next(stream) for _ in range(3)]
        provider.clock.pause()

        assert all(u.observed_at == BASE for u in first_book)
        assert provider.clock.position == BASE


class TestDeterminism:
    def test_repeat_runs_are_identical(self) -> None:
        first = list(ReplayOddsProvider(_history()).stream(LIVE))
        second = list(ReplayOddsProvider(_history()).stream(LIVE))

        assert [u.quote.canonical_id for u in first] == [u.quote.canonical_id for u in second]

    def test_speed_changes_pacing_but_not_content(self) -> None:
        # Ordering comes from a stable sort, never from wall time.
        by_speed = {}
        for speed in (PlaybackSpeed.MAX, PlaybackSpeed.FIFTY, PlaybackSpeed.REALTIME):
            quotes = _history()
            clock = ReplayClock(
                quotes[0].observed_at,
                max(q.observed_at for q in quotes),
                speed=speed,
                sleep=NoSleep(),
            )
            provider = ReplayOddsProvider(quotes, clock=clock)
            by_speed[speed] = [u.quote.canonical_id for u in provider.stream(LIVE)]

        assert by_speed[PlaybackSpeed.MAX] == by_speed[PlaybackSpeed.FIFTY]
        assert by_speed[PlaybackSpeed.MAX] == by_speed[PlaybackSpeed.REALTIME]

    def test_quotes_sharing_a_timestamp_break_ties_stably(self) -> None:
        # Otherwise a run would depend on repository iteration order.
        one = ReplayOddsProvider(_book_at(0))
        other = ReplayOddsProvider(list(reversed(_book_at(0))))

        assert [u.quote.canonical_id for u in one.stream(LIVE)] == [
            u.quote.canonical_id for u in other.stream(LIVE)
        ]


class TestControlsMidStream:
    def test_seeking_forward_skips_the_intervening_books(self) -> None:
        provider = ReplayOddsProvider(_history())
        stream = provider.stream(LIVE)

        first = next(stream)
        assert first.observed_at == BASE

        provider.clock.seek(BASE + timedelta(minutes=10))
        remaining = list(stream)

        assert all(u.observed_at == BASE + timedelta(minutes=10) for u in remaining)

    def test_seeking_backwards_replays_from_there(self) -> None:
        provider = ReplayOddsProvider(_history())
        stream = provider.stream(LIVE)

        for _ in range(6):
            next(stream)

        provider.clock.seek(BASE + timedelta(minutes=5))
        remaining = [u.observed_at for u in stream]

        assert remaining[0] == BASE + timedelta(minutes=5)

    def test_restart_replays_the_whole_history(self) -> None:
        provider = ReplayOddsProvider(_history())
        stream = provider.stream(LIVE)

        for _ in range(4):
            next(stream)

        provider.clock.restart()
        remaining = list(stream)

        assert len(remaining) == 9
        assert remaining[0].observed_at == BASE

    def test_the_clock_finishes_at_the_last_observation(self) -> None:
        provider = ReplayOddsProvider(_history())

        list(provider.stream(LIVE))

        assert provider.clock.state is ClockState.FINISHED


class TestPublishToBus:
    def test_it_publishes_every_update_on_the_odds_topic(self) -> None:
        provider = ReplayOddsProvider(_history())
        bus = EventBus()
        received: list[StreamEvent] = []
        bus.subscribe(received.append, topics=[Topic.ODDS])

        published = provider.publish_to(bus)

        assert published == 9
        assert len(received) == 9

    def test_events_carry_the_observation_time_as_occurred_at(self) -> None:
        # What makes a replayed event indistinguishable from a live one to
        # any consumer that keys off event time.
        provider = ReplayOddsProvider(_history())
        bus = EventBus()
        received: list[StreamEvent] = []
        bus.subscribe(received.append, topics=[Topic.ODDS])

        provider.publish_to(bus)

        assert received[0].occurred_at == BASE
        assert received[-1].occurred_at == BASE + timedelta(minutes=10)

    def test_sequence_numbers_are_gapless(self) -> None:
        provider = ReplayOddsProvider(_history())
        bus = EventBus()
        received: list[StreamEvent] = []
        bus.subscribe(received.append, topics=[Topic.ODDS])

        provider.publish_to(bus)

        assert [event.sequence for event in received] == list(range(1, 10))

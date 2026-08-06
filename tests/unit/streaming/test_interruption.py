"""The concurrent paths the single-threaded tests cannot reach.

Three behaviours only observable when a control lands while a consumer is
mid-wait or mid-stream, driven with a deliberately-controllable `sleep`
rather than by racing real threads -- a race would make these tests
flaky about the very thing they exist to pin down.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.data.providers.ports import DatasetType
from soccer_quant.data.providers.replay_odds import ReplayOddsProvider
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.streaming.book import LiveOddsBook
from soccer_quant.streaming.clock import ClockState, PlaybackSpeed, ReplayClock
from soccer_quant.streaming.events import EventBus, Topic

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
END = BASE + timedelta(minutes=10)
LIVE = DatasetType.MATCH_ODDS_LIVE


class SleepHook:
    """A `sleep` that runs a caller-supplied action instead of waiting.

    Stands in for another thread acting during the interval the clock has
    released its lock for -- exactly the window `wait_until` re-checks
    state across, and the only way to reach that branch deterministically.
    """

    def __init__(self, action: Callable[[], None]) -> None:
        self._action = action
        self.calls = 0

    def __call__(self, seconds: float) -> None:
        self.calls += 1
        self._action()


def _quote(selection: MatchWinnerSelection, minute: int) -> OddsQuote:
    at = BASE + timedelta(minutes=minute)
    return OddsQuote(
        fixture_id=derive_canonical_id(EntityType.FIXTURE, "eval-1"),
        bookmaker="TestBook",
        runner=MatchWinnerRunner(selection=selection),
        side=OddsSide.BACK,
        price=Decimal("2.00"),
        observed_at=at,
        ingested_at=at,
        sources=(
            SourceRef(
                provider_id="test",
                provider_native_id=f"{selection.value}-{minute}",
                retrieved_at=at,
            ),
        ),
    )


class TestPauseDuringTheSleepInterval:
    def test_a_pause_landing_mid_sleep_does_not_advance_past_the_hold(self) -> None:
        # The clock releases its lock while sleeping. A pause arriving in
        # that window must be honoured on the far side, not overrun.
        clock: list[ReplayClock] = []

        def _pause_then_resume() -> None:
            if clock[0].state is not ClockState.PAUSED:
                clock[0].pause()
                clock[0].resume()

        hook = SleepHook(_pause_then_resume)
        clock.append(ReplayClock(BASE, END, speed=PlaybackSpeed.REALTIME, sleep=hook))

        assert clock[0].wait_until(BASE + timedelta(seconds=30)) is True
        assert clock[0].position == BASE + timedelta(seconds=30)
        assert hook.calls >= 1


class TestControlDuringAWait:
    def test_a_seek_landing_mid_sleep_interrupts_the_wait(self) -> None:
        # wait_until must report False so its caller re-derives rather
        # than emitting against a position that moved underneath it.
        clock: list[ReplayClock] = []

        hook = SleepHook(lambda: clock[0].seek(BASE + timedelta(minutes=8)))
        clock.append(ReplayClock(BASE, END, speed=PlaybackSpeed.REALTIME, sleep=hook))

        assert clock[0].wait_until(BASE + timedelta(minutes=2)) is False

    def test_a_restart_landing_mid_sleep_interrupts_the_wait(self) -> None:
        clock: list[ReplayClock] = []

        hook = SleepHook(lambda: clock[0].restart())
        clock.append(ReplayClock(BASE, END, speed=PlaybackSpeed.REALTIME, sleep=hook))

        assert clock[0].wait_until(BASE + timedelta(minutes=2)) is False

    def test_the_speed_property_reports_the_current_setting(self) -> None:
        clock = ReplayClock(BASE, END, speed=PlaybackSpeed.REALTIME)

        clock.set_speed(PlaybackSpeed.FIFTY)

        assert clock.speed is PlaybackSpeed.FIFTY


class TestStreamRederivesAfterAnInterruptedWait:
    def test_a_seek_during_a_wait_redirects_the_stream(self) -> None:
        # Drives replay_odds' `continue` on an interrupted wait: the
        # pending quote is dropped and the next re-derived from the new
        # position.
        quotes = [
            _quote(MatchWinnerSelection.HOME, 0),
            _quote(MatchWinnerSelection.HOME, 5),
            _quote(MatchWinnerSelection.HOME, 10),
        ]
        clock: list[ReplayClock] = []
        seeked: list[bool] = []

        def _seek_once() -> None:
            if not seeked:
                seeked.append(True)
                clock[0].seek(BASE + timedelta(minutes=10))

        hook = SleepHook(_seek_once)
        clock.append(ReplayClock(BASE, END, speed=PlaybackSpeed.REALTIME, sleep=hook))
        provider = ReplayOddsProvider(quotes, clock=clock[0])

        emitted = [update.observed_at for update in provider.stream(LIVE)]

        # Minute 0 emits (position starts there, no wait). The wait toward
        # minute 5 is interrupted by the seek, so minute 5 is skipped.
        assert emitted == [BASE, BASE + timedelta(minutes=10)]


class TestPauseObservedAfterTheSleep:
    def test_a_pause_landing_mid_sleep_holds_before_advancing(self) -> None:
        # Reaches the far-side PAUSED re-check: the clock released its
        # lock to sleep, a pause landed, and the position must not move
        # until a resume arrives. Synchronised with Events rather than
        # timing, so it pins the behaviour instead of racing it.
        import threading

        in_sleep = threading.Event()
        may_finish = threading.Event()
        clock_box: list[ReplayClock] = []

        def _hook_action() -> None:
            in_sleep.set()
            may_finish.wait(timeout=2.0)

        clock_box.append(
            ReplayClock(BASE, END, speed=PlaybackSpeed.REALTIME, sleep=SleepHook(_hook_action))
        )
        clock = clock_box[0]
        clock.play()

        target = BASE + timedelta(seconds=30)
        result: list[bool] = []
        worker = threading.Thread(target=lambda: result.append(clock.wait_until(target)))
        worker.start()

        assert in_sleep.wait(timeout=2.0), "consumer never reached the sleep"
        clock.pause()
        may_finish.set()

        # The consumer is now blocked on the hold rather than advancing.
        worker.join(timeout=0.2)
        assert clock.position == BASE, "position advanced through a pause"

        clock.resume()
        worker.join(timeout=2.0)

        assert result == [True]
        assert clock.position == target


class TestBookIgnoresForeignPayloads:
    def test_a_non_odds_payload_on_the_odds_topic_is_ignored(self) -> None:
        # Defensive: the book must not assume every ODDS event carries an
        # OddsUpdate, since the bus itself does not enforce payload type.
        book = LiveOddsBook()
        bus = EventBus()
        book.subscribe_to(bus)

        bus.publish(Topic.ODDS, "not an odds update", occurred_at=BASE)

        assert len(book) == 0

    def test_an_empty_book_iterates_empty(self) -> None:
        assert list(LiveOddsBook().iter_records()) == []

    def test_an_out_of_order_arrival_does_not_displace_a_newer_one(self) -> None:
        # A late-delivered older observation must not overwrite the
        # current view of a quote it predates.
        book = LiveOddsBook()
        quote = _quote(MatchWinnerSelection.HOME, 0)
        book.record_arrival(quote, known_from=BASE + timedelta(minutes=5))
        book.record_arrival(quote, known_from=BASE)

        assert [q.canonical_id for q in book.iter_records()] == [quote.canonical_id]
        assert book.get(quote.canonical_id, known_at=BASE) == quote

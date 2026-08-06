"""Tests for soccer_quant.streaming.clock.

Every control the replay clock promises, plus the two properties the whole
stack rests on: position advances only by consumption (so ordering is
deterministic at any speed), and `generation` changes exactly when a
control moved the position somewhere the consumer did not ask for.

Pacing is tested with an injected `sleep` that records rather than waits --
what matters is *how long* the clock asks to wait, not that a test actually
waits that long.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.streaming.clock import ClockState, PlaybackSpeed, ReplayClock

START = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
END = START + timedelta(minutes=10)


class RecordingSleep:
    """A `sleep` that records its arguments instead of waiting."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def sleeper() -> RecordingSleep:
    return RecordingSleep()


def _clock(
    *, speed: PlaybackSpeed = PlaybackSpeed.MAX, sleeper: RecordingSleep | None = None
) -> ReplayClock:
    return ReplayClock(START, END, speed=speed, sleep=sleeper or RecordingSleep())


class TestPlaybackSpeed:
    def test_every_requested_speed_exists(self) -> None:
        assert [s.value for s in PlaybackSpeed] == [
            "0.25x",
            "0.5x",
            "1x",
            "2x",
            "5x",
            "10x",
            "50x",
            "max",
        ]

    def test_multipliers_parse_from_the_label(self) -> None:
        assert PlaybackSpeed.QUARTER.multiplier == 0.25
        assert PlaybackSpeed.REALTIME.multiplier == 1.0
        assert PlaybackSpeed.FIFTY.multiplier == 50.0

    def test_max_has_no_multiplier(self) -> None:
        # None is what makes MAX skip the clock read entirely.
        assert PlaybackSpeed.MAX.multiplier is None


class TestConstruction:
    def test_it_starts_idle_at_the_window_start(self) -> None:
        clock = _clock()

        assert clock.state is ClockState.IDLE
        assert clock.position == START
        assert clock.start == START
        assert clock.end == END

    def test_an_inverted_window_raises(self) -> None:
        with pytest.raises(DomainError, match="before its start"):
            ReplayClock(END, START)

    def test_a_degenerate_window_is_allowed(self) -> None:
        # An empty replay needs a well-formed clock; start == end is fine.
        assert ReplayClock(START, START).position == START


class TestWaitUntil:
    def test_it_advances_the_position_to_the_target(self) -> None:
        clock = _clock()
        target = START + timedelta(minutes=3)

        assert clock.wait_until(target) is True
        assert clock.position == target

    def test_max_speed_never_sleeps(self, sleeper: RecordingSleep) -> None:
        clock = _clock(speed=PlaybackSpeed.MAX, sleeper=sleeper)

        clock.wait_until(START + timedelta(minutes=5))

        assert sleeper.calls == []

    def test_realtime_sleeps_the_full_interval(self, sleeper: RecordingSleep) -> None:
        clock = _clock(speed=PlaybackSpeed.REALTIME, sleeper=sleeper)

        clock.wait_until(START + timedelta(seconds=120))

        assert sleeper.calls == [120.0]

    def test_speed_divides_the_wait(self, sleeper: RecordingSleep) -> None:
        clock = _clock(speed=PlaybackSpeed.TEN, sleeper=sleeper)

        clock.wait_until(START + timedelta(seconds=120))

        assert sleeper.calls == [12.0]

    def test_a_slower_speed_lengthens_the_wait(self, sleeper: RecordingSleep) -> None:
        clock = _clock(speed=PlaybackSpeed.QUARTER, sleeper=sleeper)

        clock.wait_until(START + timedelta(seconds=30))

        assert sleeper.calls == [120.0]

    def test_a_target_already_reached_returns_immediately(self, sleeper: RecordingSleep) -> None:
        # Quotes sharing one observed_at depend on this: the second and
        # third price of a book must not each cost a clock tick.
        clock = _clock(speed=PlaybackSpeed.REALTIME, sleeper=sleeper)
        target = START + timedelta(minutes=2)
        clock.wait_until(target)
        sleeper.calls.clear()

        assert clock.wait_until(target) is True
        assert sleeper.calls == []

    def test_it_never_moves_the_position_backwards(self) -> None:
        clock = _clock()
        clock.wait_until(START + timedelta(minutes=5))

        clock.wait_until(START + timedelta(minutes=1))

        assert clock.position == START + timedelta(minutes=5)

    def test_reaching_the_end_finishes_the_clock(self) -> None:
        clock = _clock()

        clock.wait_until(END)

        assert clock.state is ClockState.FINISHED

    def test_speed_change_takes_effect_on_the_next_wait(self, sleeper: RecordingSleep) -> None:
        clock = _clock(speed=PlaybackSpeed.REALTIME, sleeper=sleeper)
        clock.wait_until(START + timedelta(seconds=10))
        clock.set_speed(PlaybackSpeed.FIVE)

        clock.wait_until(START + timedelta(seconds=20))

        assert sleeper.calls == [10.0, 2.0]


class TestPlayPauseResume:
    def test_play_moves_idle_to_playing(self) -> None:
        clock = _clock()

        clock.play()

        assert clock.state is ClockState.PLAYING

    def test_pause_then_resume_returns_to_playing(self) -> None:
        clock = _clock()
        clock.play()

        clock.pause()
        paused = clock.state

        clock.resume()
        resumed = clock.state

        assert paused is ClockState.PAUSED
        assert resumed is ClockState.PLAYING

    def test_pause_blocks_a_waiting_consumer_until_resumed(self) -> None:
        # The control that only means anything across threads.
        clock = _clock()
        clock.play()
        clock.pause()
        released = threading.Event()

        def _consume() -> None:
            clock.wait_until(START + timedelta(minutes=1))
            released.set()

        worker = threading.Thread(target=_consume, daemon=True)
        worker.start()

        assert not released.wait(timeout=0.1), "wait_until returned while paused"

        clock.resume()
        assert released.wait(timeout=2.0), "wait_until stayed blocked after resume"
        worker.join(timeout=2.0)

    def test_play_is_idempotent(self) -> None:
        clock = _clock()
        clock.play()
        clock.play()

        assert clock.state is ClockState.PLAYING

    def test_pause_is_idempotent(self) -> None:
        clock = _clock()
        clock.play()
        clock.pause()
        clock.pause()

        assert clock.state is ClockState.PAUSED

    def test_neither_control_revives_a_finished_clock(self) -> None:
        clock = _clock()
        clock.wait_until(END)

        clock.play()
        assert clock.state is ClockState.FINISHED

        clock.pause()
        assert clock.state is ClockState.FINISHED


class TestRestart:
    def test_it_returns_to_the_start_and_to_idle(self) -> None:
        clock = _clock()
        clock.wait_until(START + timedelta(minutes=5))

        clock.restart()

        assert clock.position == START
        assert clock.state is ClockState.IDLE

    def test_it_bumps_the_generation(self) -> None:
        clock = _clock()
        before = clock.generation

        clock.restart()

        assert clock.generation != before

    def test_it_releases_a_paused_consumer(self) -> None:
        clock = _clock()
        clock.play()
        clock.pause()
        released = threading.Event()

        def _consume() -> None:
            clock.wait_until(START + timedelta(minutes=1))
            released.set()

        worker = threading.Thread(target=_consume, daemon=True)
        worker.start()
        assert not released.wait(timeout=0.1)

        clock.restart()

        assert released.wait(timeout=2.0), "restart did not release the paused consumer"
        worker.join(timeout=2.0)

    def test_a_wait_spanning_a_restart_reports_the_interruption(self) -> None:
        # The signal the stream relies on: False means the position moved
        # somewhere the consumer did not ask for, so whatever it was about
        # to emit must be re-derived rather than yielded.
        clock = _clock()
        clock.play()
        clock.pause()
        result: list[bool] = []
        started = threading.Event()

        def _consume() -> None:
            started.set()
            result.append(clock.wait_until(START + timedelta(minutes=1)))

        worker = threading.Thread(target=_consume, daemon=True)
        worker.start()
        started.wait(timeout=2.0)
        assert not result, "wait_until returned while paused"

        clock.restart()
        worker.join(timeout=2.0)

        assert result == [False]


class TestSeek:
    def test_it_jumps_to_the_target(self) -> None:
        clock = _clock()
        target = START + timedelta(minutes=7)

        clock.seek(target)

        assert clock.position == target
        assert clock.state is ClockState.PLAYING

    def test_it_bumps_the_generation(self) -> None:
        clock = _clock()
        before = clock.generation

        clock.seek(START + timedelta(minutes=2))

        assert clock.generation != before

    def test_seeking_to_the_end_finishes(self) -> None:
        clock = _clock()

        clock.seek(END)

        assert clock.state is ClockState.FINISHED

    def test_seeking_back_out_of_finished_resumes_playing(self) -> None:
        # A UI scrubber must be able to drag back from the end without a
        # separate restart.
        clock = _clock()
        clock.wait_until(END)

        clock.seek(START + timedelta(minutes=1))

        assert clock.state is ClockState.PLAYING

    def test_seeking_backwards_is_allowed(self) -> None:
        clock = _clock()
        clock.wait_until(START + timedelta(minutes=8))

        clock.seek(START + timedelta(minutes=2))

        assert clock.position == START + timedelta(minutes=2)

    def test_seeking_before_the_window_raises(self) -> None:
        # Clamping silently would let a scrubber bug read as a replay that
        # merely ended early.
        clock = _clock()

        with pytest.raises(DomainError, match="outside the replay window"):
            clock.seek(START - timedelta(seconds=1))

    def test_seeking_past_the_window_raises(self) -> None:
        clock = _clock()

        with pytest.raises(DomainError, match="outside the replay window"):
            clock.seek(END + timedelta(seconds=1))

    def test_it_releases_a_paused_consumer(self) -> None:
        clock = _clock()
        clock.play()
        clock.pause()
        released = threading.Event()

        def _consume() -> None:
            clock.wait_until(START + timedelta(minutes=1))
            released.set()

        worker = threading.Thread(target=_consume, daemon=True)
        worker.start()
        assert not released.wait(timeout=0.1)

        clock.seek(START + timedelta(minutes=5))

        assert released.wait(timeout=2.0), "seek did not release the paused consumer"
        worker.join(timeout=2.0)


class TestDeterminism:
    def test_the_same_controls_produce_the_same_positions_at_any_speed(self) -> None:
        # Position advances by consumption, never by wall time, so speed
        # changes pacing and nothing else.
        targets = [START + timedelta(minutes=n) for n in (1, 3, 4, 9)]

        positions_by_speed = []
        for speed in (PlaybackSpeed.MAX, PlaybackSpeed.REALTIME, PlaybackSpeed.FIFTY):
            clock = _clock(speed=speed)
            positions_by_speed.append([(clock.wait_until(t), clock.position) for t in targets])

        assert positions_by_speed[0] == positions_by_speed[1] == positions_by_speed[2]

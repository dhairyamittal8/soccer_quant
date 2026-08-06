"""The replay clock: play, pause, resume, restart, seek, and playback speed
over a window of event time (ADR-0012).

Deliberately *not* part of `StreamingDataProvider`. A real venue feed has
no pause button, and a port that implied one would be describing the
replay rather than the contract every provider shares. The clock belongs
to the replay provider that owns it; a consumer written against the port
cannot tell the difference and does not need to.

**Position advances by consumption, not by wall time.** `wait_until` is
the only thing that moves the clock forward, and it moves it exactly to
the target it was asked for. Wall time is consulted solely to *pace* that
advance -- at `PlaybackSpeed.MAX` it is not consulted at all. Two
consequences follow, and both are the point:

- Ordering and content are fully deterministic. Given the same events and
  the same control calls, the same events come out in the same order,
  every time, at every speed.
- The whole stack is testable without sleeping, by injecting `sleep` (or
  simply running at `MAX`), rather than by making tests wait in real time
  for something whose timing is not what is under test.

Thread-safe by design: controls are meant to be called from a UI thread
while a stream is being consumed on another. Every mutation takes the
lock, and `pause` blocks the consuming thread inside `wait_until` rather
than spinning.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from enum import StrEnum

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.types import UtcDatetime


class PlaybackSpeed(StrEnum):
    """How fast event time advances relative to wall time.

    A `StrEnum` rather than a bare float so the set is closed, validated,
    and directly serialisable to a UI control without a mapping table on
    the other side.
    """

    QUARTER = "0.25x"
    HALF = "0.5x"
    REALTIME = "1x"
    DOUBLE = "2x"
    FIVE = "5x"
    TEN = "10x"
    FIFTY = "50x"
    MAX = "max"
    """As fast as the consumer can take events: no pacing, no sleeping, no
    clock read at all. The mode every test and every backfill uses."""

    @property
    def multiplier(self) -> float | None:
        """Event seconds per wall second, or `None` for unbounded."""
        return None if self is PlaybackSpeed.MAX else float(self.value.removesuffix("x"))


class ClockState(StrEnum):
    """Where the clock is in its lifecycle."""

    IDLE = "idle"
    """Constructed or restarted; `play()` has not been called."""

    PLAYING = "playing"
    PAUSED = "paused"
    FINISHED = "finished"
    """Position has reached the end of the replay window."""


class ReplayClock:
    """A controllable position within `[start, end]` of event time."""

    def __init__(
        self,
        start: UtcDatetime,
        end: UtcDatetime,
        *,
        speed: PlaybackSpeed = PlaybackSpeed.MAX,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """
        Args:
            start: Event-time position the clock begins and restarts at.
            end: Event-time position at which the clock reports `FINISHED`.
            speed: Initial playback speed. Defaults to `MAX` -- the
                deterministic, non-sleeping mode -- so that constructing a
                clock never silently introduces real waiting.
            monotonic: Wall-clock source, injectable for tests. Only read
                when pacing at a finite speed.
            sleep: How to wait, injectable for tests.

        Raises:
            DomainError: If `end` is before `start`.
        """
        if end < start:
            raise DomainError(f"replay window end {end!r} is before its start {start!r}")

        self._start = start
        self._end = end
        self._speed = speed
        self._monotonic = monotonic
        self._sleep = sleep

        self._lock = threading.RLock()
        self._resumed = threading.Event()
        self._resumed.set()
        self._position = start
        self._state = ClockState.IDLE
        self._generation = 0

    @property
    def start(self) -> UtcDatetime:
        return self._start

    @property
    def end(self) -> UtcDatetime:
        return self._end

    @property
    def position(self) -> UtcDatetime:
        """Current event-time position."""
        with self._lock:
            return self._position

    @property
    def state(self) -> ClockState:
        with self._lock:
            return self._state

    @property
    def speed(self) -> PlaybackSpeed:
        with self._lock:
            return self._speed

    @property
    def generation(self) -> int:
        """Bumped by `restart` and `seek`.

        A consumer mid-iteration compares this before and after a wait: a
        change means the position moved somewhere it did not ask for, and
        whatever it was about to emit may no longer be the next event. It
        is what lets a seek take effect immediately instead of at the end
        of the current pass.
        """
        with self._lock:
            return self._generation

    def play(self) -> None:
        """Begin, or resume from paused. Idempotent while already playing."""
        with self._lock:
            if self._state is ClockState.FINISHED:
                return
            self._state = ClockState.PLAYING
            self._resumed.set()

    def pause(self) -> None:
        """Hold position. A consumer blocked in `wait_until` stays blocked
        until `resume`/`play`. Idempotent; a no-op once finished."""
        with self._lock:
            if self._state is ClockState.FINISHED:
                return
            self._state = ClockState.PAUSED
            self._resumed.clear()

    def resume(self) -> None:
        """Alias for `play`, for callers that distinguish the two verbs."""
        self.play()

    def restart(self) -> None:
        """Return to `start` and to `IDLE`, releasing anyone paused.

        Bumps `generation`, so a consumer mid-iteration re-derives its
        position rather than continuing from where it was.
        """
        with self._lock:
            self._position = self._start
            self._state = ClockState.IDLE
            self._generation += 1
            self._resumed.set()

    def seek(self, to: UtcDatetime) -> None:
        """Jump to `to`, clamped into `[start, end]`.

        Bumps `generation`. Seeking to `end` finishes the clock; seeking
        backwards out of `FINISHED` resumes playing, so a UI scrubber can
        drag back from the end without a separate restart.

        Raises:
            DomainError: If `to` is outside `[start, end]`. Clamping
                silently would let a scrubber bug read as a replay that
                merely ended early.
        """
        if not (self._start <= to <= self._end):
            raise DomainError(
                f"seek target {to!r} is outside the replay window "
                f"[{self._start!r}, {self._end!r}]"
            )
        with self._lock:
            self._position = to
            self._generation += 1
            self._state = ClockState.FINISHED if to >= self._end else ClockState.PLAYING
            self._resumed.set()

    def set_speed(self, speed: PlaybackSpeed) -> None:
        """Change pacing. Takes effect on the next `wait_until`."""
        with self._lock:
            self._speed = speed

    def wait_until(self, target: UtcDatetime) -> bool:
        """Advance the position to `target`, pacing at the current speed.

        Blocks while paused. Returns as soon as the position reaches
        `target`, or immediately if it is already at or past it.

        Returns:
            Whether the advance completed against the same `generation` it
            began with. `False` means a `restart` or `seek` intervened and
            the caller must re-derive what comes next rather than emitting
            whatever it was holding -- the position is no longer where the
            caller believes.
        """
        generation = self.generation

        while True:
            self._resumed.wait()

            with self._lock:
                if self._generation != generation:
                    return False
                if self._position >= target:
                    self._advance_locked(target)
                    return True
                # Read into a local: the state is re-read from scratch on
                # the far side of the sleep below, because the lock is
                # released across it and another thread may pause in the
                # meantime. Comparing the attribute directly in both
                # places would read as one narrowed check rather than two
                # independent ones.
                state = self._state
                if state is ClockState.PAUSED:
                    # Reachable only by a race: `_resumed` was set, and a
                    # pause landed again before this thread took the lock.
                    # An optimisation, not the correctness guarantee --
                    # skipping a sleep we would immediately discard. The
                    # far-side re-check after the sleep is what actually
                    # guarantees a pause is honoured, and that one is
                    # covered. Left deliberately untested rather than
                    # forcing a race a test could only make flaky.
                    continue

                multiplier = self._speed.multiplier
                if multiplier is None:
                    self._advance_locked(target)
                    return True
                remaining = (target - self._position).total_seconds() / multiplier

            # Slept outside the lock: holding it would block every control
            # for the whole interval, which is exactly when a pause needs
            # to be responsive.
            self._sleep(remaining)

            with self._lock:
                if self._generation != generation:
                    return False
                if self._state is ClockState.PAUSED:
                    # Paused while we slept -- go round again and block on
                    # `_resumed` rather than advancing past the hold.
                    continue
                self._advance_locked(target)
                return True

    def _advance_locked(self, target: UtcDatetime) -> None:
        """Move the position forward to `target` and settle the state.

        Never moves backwards: `wait_until` is an advance, and a target
        behind the current position (a seek past it, then an event that
        had already been passed) must not rewind what has been emitted.
        """
        if target > self._position:
            self._position = target
        if self._position >= self._end:
            self._state = ClockState.FINISHED
        elif self._state is ClockState.IDLE:
            self._state = ClockState.PLAYING

"""The in-process event bus every live consumer subscribes to (ADR-0012).

Synchronous and direct: publishing is a call into each subscriber, with no
queue, no thread pool, and no serialization on the hot path. There is one
process, the publication path does no I/O, and an event loop or broker
would add machinery in exchange for nothing measurable at this scale --
see ADR-0012's alternatives for when that stops being true.

**Two timestamps, and they are the whole trick.** `occurred_at` is the
observation's own instant; `published_at` is when the bus delivered it. In
a real feed they are near-identical; in a replay at 50x they diverge
wildly. A subscriber that keys off `occurred_at` -- charting odds
movement, computing CLV against kickoff -- behaves identically either way,
which is what "replay is indistinguishable from live" has to mean to be
worth claiming.

**Sequence numbers** are monotonic per bus, so a consumer can detect a gap
or an out-of-order delivery instead of silently rendering one. A UI that
reconnects resumes from the last sequence it saw.

Only `OddsUpdate` has a producer today, so only `OddsUpdate` exists. The
other topics are declared because subscription and routing must already be
shaped for them -- adding one is a new payload type and a producer, never
a change to this module's interface (ADR-0012). Declaring eight empty
payload classes ahead of their producers would be exactly the ahead-of-need
work `ARCHITECTURE.md` §8.2 warns against.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.schemas.odds import OddsQuote


class Topic(StrEnum):
    """What an event is about.

    The full set the live loop and its terminal will publish, declared
    together so routing and subscription filters are stable from the
    start. `ODDS` is the only one with a producer in M14 commit 2.
    """

    ODDS = "odds"
    RECOMMENDATION = "recommendation"
    BANKROLL = "bankroll"
    EXPECTED_VALUE = "expected_value"
    CLOSING_LINE_VALUE = "closing_line_value"
    RISK = "risk"
    MODEL_DECISION = "model_decision"
    LOG = "log"


@dataclass(frozen=True, slots=True)
class OddsUpdate:
    """One price observation arriving on the stream.

    Carries the canonical `OddsQuote` itself rather than a flattened copy
    of its fields: every consumer downstream already speaks that schema,
    and a parallel shape would be one more thing to keep in step with it.
    """

    quote: OddsQuote

    @property
    def observed_at(self) -> UtcDatetime:
        return self.quote.observed_at


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """One published event, with both of its timestamps and its sequence."""

    sequence: int
    """Monotonic within one bus, starting at 1. A gap means a lost event."""

    topic: Topic
    occurred_at: UtcDatetime
    """When the thing itself happened -- for `OddsUpdate`, the quote's own
    `observed_at`. What a consumer should key off, so that replayed and
    live events are handled by the same code."""

    published_at: UtcDatetime
    """When this bus delivered it. Wall clock, and therefore the *only*
    field whose value differs between a replay and a real feed."""

    payload: Any
    """The topic's payload -- `OddsUpdate` for `Topic.ODDS`. Typed `Any`
    because the payload union has one member today and a `match` on
    `topic` is how a consumer narrows it; a premature union of eight
    types, seven of them unproduced, would type nothing real."""


Handler = Callable[[StreamEvent], None]
"""What a subscriber provides. Called synchronously, in subscription order."""


@dataclass(frozen=True, slots=True)
class Subscription:
    """A handle for unsubscribing. Returned by `EventBus.subscribe`."""

    _bus: EventBus
    _handler: Handler
    _topics: frozenset[Topic] | None

    def cancel(self) -> None:
        """Stop delivering to this subscriber. Idempotent."""
        self._bus._unsubscribe(self)


@dataclass(frozen=True, slots=True)
class DeliveryFailure:
    """A subscriber that raised, captured rather than propagated."""

    event: StreamEvent
    handler: Handler
    error: BaseException


class EventBus:
    """Typed publish/subscribe over `Topic`, synchronous and in-process."""

    def __init__(self, *, now: Callable[[], UtcDatetime] | None = None) -> None:
        """
        Args:
            now: Source of `published_at`, injectable so tests need not
                assert against a moving wall clock. Defaults to UTC now.
        """
        self._now = now if now is not None else lambda: datetime.now(UTC)
        self._lock = threading.RLock()
        self._subscriptions: list[Subscription] = []
        self._sequence = 0
        self._failures: list[DeliveryFailure] = []

    @property
    def sequence(self) -> int:
        """The last sequence number issued; `0` before anything published."""
        with self._lock:
            return self._sequence

    @property
    def failures(self) -> tuple[DeliveryFailure, ...]:
        """Every subscriber exception captured so far.

        Retained rather than discarded: a panel that silently stopped
        updating because its handler raises on every event is precisely
        the failure an operator must be able to see.
        """
        with self._lock:
            return tuple(self._failures)

    def subscribe(self, handler: Handler, *, topics: Iterable[Topic] | None = None) -> Subscription:
        """Deliver events to `handler`.

        Args:
            handler: Called synchronously with each matching event.
            topics: Restrict to these topics; `None` (the default)
                subscribes to all, including topics added later.

        Returns:
            A `Subscription`; call `.cancel()` to stop.
        """
        subscription = Subscription(
            _bus=self,
            _handler=handler,
            _topics=frozenset(topics) if topics is not None else None,
        )
        with self._lock:
            self._subscriptions.append(subscription)
        return subscription

    def _unsubscribe(self, subscription: Subscription) -> None:
        with self._lock:
            if subscription in self._subscriptions:
                self._subscriptions.remove(subscription)

    def publish(self, topic: Topic, payload: Any, *, occurred_at: UtcDatetime) -> StreamEvent:
        """Publish one event to every matching subscriber, in order.

        A handler that raises is recorded in `failures` and delivery
        continues to the rest: a terminal panel with a rendering bug must
        not be able to halt a trading loop, the same failure isolation §5
        applies to providers.

        Returns:
            The published event, so a caller can record its sequence.
        """
        with self._lock:
            self._sequence += 1
            event = StreamEvent(
                sequence=self._sequence,
                topic=topic,
                occurred_at=occurred_at,
                published_at=self._now(),
                payload=payload,
            )
            # Snapshot under the lock, deliver outside it: a handler that
            # subscribes or cancels during delivery must not mutate the
            # list being iterated, and must not deadlock on the re-entrant
            # lock either.
            targets = [
                subscription
                for subscription in self._subscriptions
                if subscription._topics is None or topic in subscription._topics
            ]

        for subscription in targets:
            try:
                subscription._handler(event)
            except Exception as error:
                with self._lock:
                    self._failures.append(
                        DeliveryFailure(event=event, handler=subscription._handler, error=error)
                    )

        return event

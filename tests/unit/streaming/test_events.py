"""Tests for soccer_quant.streaming.events.

The bus's contract: ordered synchronous delivery, monotonic sequence
numbers, topic filtering, working unsubscription, both timestamps carried,
and -- the one that matters operationally -- a subscriber that raises does
not take the others down with it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.streaming.events import EventBus, OddsUpdate, StreamEvent, Topic

OCCURRED = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
PUBLISHED = datetime(2026, 8, 6, 9, 0, tzinfo=UTC)


def _quote(price: str = "2.00", *, observed_at: datetime = OCCURRED) -> OddsQuote:
    fixture_id = derive_canonical_id(EntityType.FIXTURE, "eval-1")
    return OddsQuote(
        fixture_id=fixture_id,
        bookmaker="TestBook",
        runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=observed_at,
        ingested_at=observed_at,
        sources=(SourceRef(provider_id="test", provider_native_id="q", retrieved_at=observed_at),),
    )


@pytest.fixture
def bus() -> EventBus:
    return EventBus(now=lambda: PUBLISHED)


class TestOddsUpdate:
    def test_it_exposes_the_quotes_own_observation_time(self) -> None:
        update = OddsUpdate(quote=_quote())

        assert update.observed_at == OCCURRED


class TestPublish:
    def test_a_subscriber_receives_the_event(self, bus: EventBus) -> None:
        received: list[StreamEvent] = []
        bus.subscribe(received.append)

        bus.publish(Topic.ODDS, OddsUpdate(quote=_quote()), occurred_at=OCCURRED)

        assert len(received) == 1
        assert received[0].topic is Topic.ODDS

    def test_both_timestamps_are_carried(self, bus: EventBus) -> None:
        # The whole trick: occurred_at is the observation's own instant,
        # published_at is the bus's. A replay diverges them; a consumer
        # keying off occurred_at cannot tell.
        received: list[StreamEvent] = []
        bus.subscribe(received.append)

        bus.publish(Topic.ODDS, OddsUpdate(quote=_quote()), occurred_at=OCCURRED)

        assert received[0].occurred_at == OCCURRED
        assert received[0].published_at == PUBLISHED

    def test_sequence_numbers_start_at_one_and_increment(self, bus: EventBus) -> None:
        assert bus.sequence == 0

        first = bus.publish(Topic.ODDS, OddsUpdate(quote=_quote()), occurred_at=OCCURRED)
        second = bus.publish(Topic.ODDS, OddsUpdate(quote=_quote()), occurred_at=OCCURRED)

        assert (first.sequence, second.sequence) == (1, 2)
        assert bus.sequence == 2

    def test_delivery_is_in_subscription_order(self, bus: EventBus) -> None:
        order: list[str] = []
        bus.subscribe(lambda _event: order.append("first"))
        bus.subscribe(lambda _event: order.append("second"))

        bus.publish(Topic.ODDS, OddsUpdate(quote=_quote()), occurred_at=OCCURRED)

        assert order == ["first", "second"]

    def test_publish_returns_the_event_it_delivered(self, bus: EventBus) -> None:
        event = bus.publish(Topic.ODDS, OddsUpdate(quote=_quote()), occurred_at=OCCURRED)

        assert event.sequence == 1
        assert isinstance(event.payload, OddsUpdate)

    def test_publishing_with_no_subscribers_is_harmless(self, bus: EventBus) -> None:
        assert bus.publish(Topic.ODDS, None, occurred_at=OCCURRED).sequence == 1


class TestTopicFiltering:
    def test_a_filtered_subscriber_sees_only_its_topics(self, bus: EventBus) -> None:
        odds: list[StreamEvent] = []
        bus.subscribe(odds.append, topics=[Topic.ODDS])

        bus.publish(Topic.ODDS, OddsUpdate(quote=_quote()), occurred_at=OCCURRED)
        bus.publish(Topic.BANKROLL, None, occurred_at=OCCURRED)

        assert [event.topic for event in odds] == [Topic.ODDS]

    def test_an_unfiltered_subscriber_sees_every_topic(self, bus: EventBus) -> None:
        seen: list[StreamEvent] = []
        bus.subscribe(seen.append)

        bus.publish(Topic.ODDS, None, occurred_at=OCCURRED)
        bus.publish(Topic.RISK, None, occurred_at=OCCURRED)
        bus.publish(Topic.LOG, None, occurred_at=OCCURRED)

        assert [event.topic for event in seen] == [Topic.ODDS, Topic.RISK, Topic.LOG]

    def test_every_declared_topic_is_routable(self, bus: EventBus) -> None:
        # The topics with no producer yet must already route, or adding one
        # later would mean changing the bus (ADR-0012).
        for topic in Topic:
            received: list[StreamEvent] = []
            subscription = bus.subscribe(received.append, topics=[topic])

            bus.publish(topic, None, occurred_at=OCCURRED)
            subscription.cancel()

            assert [event.topic for event in received] == [topic]


class TestSubscription:
    def test_cancelling_stops_delivery(self, bus: EventBus) -> None:
        received: list[StreamEvent] = []
        subscription = bus.subscribe(received.append)

        bus.publish(Topic.ODDS, None, occurred_at=OCCURRED)
        subscription.cancel()
        bus.publish(Topic.ODDS, None, occurred_at=OCCURRED)

        assert len(received) == 1

    def test_cancelling_twice_is_harmless(self, bus: EventBus) -> None:
        subscription = bus.subscribe(lambda _event: None)

        subscription.cancel()
        subscription.cancel()

        assert bus.publish(Topic.ODDS, None, occurred_at=OCCURRED).sequence == 1

    def test_cancelling_during_delivery_does_not_disturb_the_current_publish(
        self, bus: EventBus
    ) -> None:
        # Subscribers are snapshotted under the lock and delivered outside
        # it, so a handler mutating the list mid-delivery is safe.
        received: list[StreamEvent] = []
        holder: list[object] = []

        def _self_cancelling(event: StreamEvent) -> None:
            received.append(event)
            holder[0].cancel()  # type: ignore[attr-defined]

        holder.append(bus.subscribe(_self_cancelling))
        second: list[StreamEvent] = []
        bus.subscribe(second.append)

        bus.publish(Topic.ODDS, None, occurred_at=OCCURRED)
        bus.publish(Topic.ODDS, None, occurred_at=OCCURRED)

        assert len(received) == 1
        assert len(second) == 2


class TestFailureIsolation:
    def test_a_raising_subscriber_does_not_stop_the_others(self, bus: EventBus) -> None:
        # A terminal panel with a rendering bug must not be able to halt a
        # trading loop.
        survivor: list[StreamEvent] = []

        def _broken(_event: StreamEvent) -> None:
            raise RuntimeError("panel exploded")

        bus.subscribe(_broken)
        bus.subscribe(survivor.append)

        bus.publish(Topic.ODDS, None, occurred_at=OCCURRED)

        assert len(survivor) == 1

    def test_the_failure_is_recorded_rather_than_discarded(self, bus: EventBus) -> None:
        # A panel that silently stopped updating is exactly what an
        # operator has to be able to see.
        def _broken(_event: StreamEvent) -> None:
            raise RuntimeError("panel exploded")

        bus.subscribe(_broken)
        bus.publish(Topic.ODDS, None, occurred_at=OCCURRED)

        failures = bus.failures
        assert len(failures) == 1
        assert isinstance(failures[0].error, RuntimeError)
        assert failures[0].event.sequence == 1

    def test_publishing_continues_after_a_failure(self, bus: EventBus) -> None:
        def _broken(_event: StreamEvent) -> None:
            raise RuntimeError("panel exploded")

        bus.subscribe(_broken)

        bus.publish(Topic.ODDS, None, occurred_at=OCCURRED)
        bus.publish(Topic.ODDS, None, occurred_at=OCCURRED + timedelta(seconds=1))

        assert len(bus.failures) == 2
        assert bus.sequence == 2

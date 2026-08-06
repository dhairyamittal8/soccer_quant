"""`LiveOddsBook`: current book state assembled from the event stream, and
readable as a `RecordRepository[OddsQuote]` (ADR-0012).

This is the single piece that lets `pipelines.live_pricing.recommend`
consume a live or replayed feed with no change at all. That function takes
a `RecordRepository[OddsQuote]` and a point-in-time cutoff; this is one,
fed by the stream instead of by ingestion.

**Why arrival time is stored beside the quote rather than stamped onto
it.** A replayed historical quote carries the `ingested_at` of its
original ingestion, which is typically months *after* the `observed_at`
being replayed -- a season CSV lands in one batch long after the matches
it prices. Filtering `known_at` against that stored `ingested_at` would
hide every quote at the replay position, and the two obvious fixes are
both wrong: re-stamping `ingested_at` mutates provenance on a canonical
record, and ignoring `known_at` breaks the repository contract silently.

So each quote is stored alongside the instant it *arrived on the stream*,
`known_at` filters against that, and the record itself is never touched.
The point-in-time guarantee then holds for exactly the right reason: the
system genuinely did not know the fact until the stream delivered it. The
same code serves a real feed, where arrival time simply is now.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime

from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.streaming.events import EventBus, OddsUpdate, StreamEvent, Subscription, Topic


@dataclass(frozen=True, slots=True)
class _Arrival:
    """One quote, and the stream instant at which it became known."""

    quote: OddsQuote
    known_from: UtcDatetime


class LiveOddsBook:
    """Stream-fed `RecordRepository[OddsQuote]`.

    Thread-safe: the stream may be consumed on one thread while the
    pricing loop reads on another.
    """

    def __init__(self) -> None:
        self._arrivals: list[_Arrival] = []
        self._lock = threading.RLock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._arrivals)

    def record_arrival(self, quote: OddsQuote, *, known_from: UtcDatetime) -> None:
        """Store `quote` as having become known at `known_from`."""
        with self._lock:
            self._arrivals.append(_Arrival(quote=quote, known_from=known_from))

    def subscribe_to(self, bus: EventBus) -> Subscription:
        """Feed this book from `bus`'s odds events.

        Uses each event's `occurred_at` as the arrival instant rather than
        its `published_at`, so a book built by replay is identical to one
        built live -- the same reason every consumer keys off event time
        (ADR-0012).
        """

        def _handle(event: StreamEvent) -> None:
            payload = event.payload
            if isinstance(payload, OddsUpdate):
                self.record_arrival(payload.quote, known_from=event.occurred_at)

        return bus.subscribe(_handle, topics=[Topic.ODDS])

    def _visible(self, known_at: datetime | None) -> list[_Arrival]:
        with self._lock:
            return [
                arrival
                for arrival in self._arrivals
                if known_at is None or arrival.known_from <= known_at
            ]

    def add_all(self, records: Iterable[OddsQuote]) -> int:
        """Not supported: this book is fed by the stream, not written to.

        Present because `RecordRepository` declares it. Raising rather than
        quietly accepting keeps the stream the only way a quote enters,
        which is what makes `known_from` mean what it claims.
        """
        raise NotImplementedError(
            "LiveOddsBook is fed by the event stream; use record_arrival or subscribe_to"
        )

    def get(
        self, canonical_id: CanonicalId, *, known_at: datetime | None = None
    ) -> OddsQuote | None:
        candidates = [
            arrival
            for arrival in self._visible(known_at)
            if arrival.quote.canonical_id == canonical_id
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda arrival: arrival.known_from).quote

    def require(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> OddsQuote:
        quote = self.get(canonical_id, known_at=known_at)
        if quote is None:
            raise RecordNotFoundError(f"no quote known for {canonical_id!r} as of {known_at!r}")
        return quote

    def iter_records(self, *, known_at: datetime | None = None) -> Iterator[OddsQuote]:
        """The latest arrival per canonical ID, as of `known_at`.

        One quote per identity, matching every other `RecordRepository`
        implementation: a caller receiving two arrivals of one quote would
        double-count it in any aggregate, and the error would be invisible
        in the result.
        """
        latest: dict[CanonicalId, _Arrival] = {}
        for arrival in self._visible(known_at):
            current = latest.get(arrival.quote.canonical_id)
            if current is None or arrival.known_from >= current.known_from:
                latest[arrival.quote.canonical_id] = arrival
        return iter([arrival.quote for arrival in latest.values()])

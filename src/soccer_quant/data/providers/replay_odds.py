"""`ReplayOddsProvider`: already-ingested odds history, re-emitted as a live
stream (M14 commit 2; ADR-0012).

The first `StreamingDataProvider`, and deliberately not a vendor. No live
odds feed is contracted -- `ARCHITECTURE.md` §8 notes live and exchange
odds *"typically require paid API access"* -- and building the loop, the
stream, and the terminal against a deterministic replay first means all
three are exercised before any credential or capital is involved. That
only pays off if the replay is indistinguishable from a real feed at the
port boundary, which is why the playback controls live on the clock this
provider owns rather than on `StreamingDataProvider` itself.

**Never emits a future observation.** Every yield is gated on
`ReplayClock.wait_until(quote.observed_at)`, so an observation is
published only once replay time has actually reached it. Combined with
`LiveOddsBook` recording arrival at `occurred_at`, a consumer reading
point-in-time at the replay position sees exactly the book that existed
then -- the same no-lookahead guarantee `ARCHITECTURE.md` §8.1 puts on the
feature store and backtest, applied to the live path.

**Deterministic and reproducible.** Ordering comes from a stable sort on
`(observed_at, canonical_id)`, never from wall time; the clock consults a
wall clock only to *pace*, and at `PlaybackSpeed.MAX` not even then. The
same source records replay in the same order every time, at every speed.
Ties on `observed_at` -- a book whose three prices share one timestamp,
which is the normal case for a CSV-sourced snapshot -- break on canonical
ID so that a run is byte-identical to the one before it rather than
dependent on repository iteration order.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime

from soccer_quant.core.exceptions import ProviderUnavailableError
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.providers.ports import (
    ComplianceFlag,
    DatasetType,
    ProviderTier,
    UpdatePattern,
)
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.streaming.clock import PlaybackSpeed, ReplayClock
from soccer_quant.streaming.events import EventBus, OddsUpdate, Topic

PROVIDER_ID = "replay_odds"

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
"""Degenerate window for an empty replay -- see `__init__`."""


class ReplayOddsProvider:
    """Replays a fixed sequence of `OddsQuote`s as a live odds stream."""

    def __init__(
        self,
        quotes: Sequence[OddsQuote],
        *,
        speed: PlaybackSpeed = PlaybackSpeed.MAX,
        clock: ReplayClock | None = None,
    ) -> None:
        """
        Args:
            quotes: The history to replay, in any order -- sorted here.
                Typically every quote a `RecordRepository[OddsQuote]` holds
                for the window being replayed.
            speed: Initial playback speed, used to build the default
                clock. Ignored when `clock` is supplied.
            clock: An existing clock to drive playback, for a caller that
                wants to share one across providers or inject test
                doubles for `sleep`. Built from `quotes`' own time span
                when omitted.

        Raises:
            DomainError: Via `ReplayClock`, if the derived window is
                invalid. Cannot arise from a non-empty `quotes`, whose
                span is sorted; reachable only via an explicit `clock`.
        """
        self._quotes = tuple(
            sorted(quotes, key=lambda quote: (quote.observed_at, quote.canonical_id))
        )

        if clock is not None:
            self._clock = clock
        elif self._quotes:
            self._clock = ReplayClock(
                self._quotes[0].observed_at,
                self._quotes[-1].observed_at,
                speed=speed,
            )
        else:
            # An empty replay still needs a well-formed clock so that
            # `clock` is never `None` for a caller wiring up controls
            # before data arrives. Any instant serves; the stream yields
            # nothing regardless.
            self._clock = ReplayClock(_EPOCH, _EPOCH, speed=speed)

    @property
    def provider_id(self) -> str:
        return PROVIDER_ID

    @property
    def tier(self) -> ProviderTier:
        """Free: this replays data already held, and calls nothing."""
        return ProviderTier.FREE

    @property
    def compliance_flag(self) -> ComplianceFlag:
        """`CLEAR`: replaying data already ingested under another
        provider's flag adds no new legal standing of its own."""
        return ComplianceFlag.CLEAR

    @property
    def streamed_datasets(self) -> frozenset[DatasetType]:
        return frozenset({DatasetType.MATCH_ODDS_LIVE})

    def update_pattern(self, dataset: DatasetType) -> UpdatePattern:
        """`EVENT_STREAM` -- every observation is a distinct fact, not a
        revision of an earlier one (`ports.UpdatePattern.EVENT_STREAM`)."""
        self._require_streamable(dataset)
        return UpdatePattern.EVENT_STREAM

    @property
    def clock(self) -> ReplayClock:
        """Playback control: play, pause, resume, restart, seek, speed.

        Not part of `StreamingDataProvider` -- see this module's docstring
        and ADR-0012 on why a port that implied a pause button would be
        describing the replay rather than the contract.
        """
        return self._clock

    @property
    def quote_count(self) -> int:
        return len(self._quotes)

    def _require_streamable(self, dataset: DatasetType) -> None:
        if dataset not in self.streamed_datasets:
            raise ProviderUnavailableError(
                f"{PROVIDER_ID} does not stream {dataset}", provider_id=PROVIDER_ID
            )

    def _cursor_for(self, position: UtcDatetime) -> int:
        """Index of the first quote at or after `position` in event time.

        "At or after", not "after", so that seeking to an instant replays
        that instant rather than skipping it -- and so a replay does not
        silently drop whatever happened at its own first timestamp, which
        is where the clock starts.
        """
        for index, quote in enumerate(self._quotes):
            if quote.observed_at >= position:
                return index
        return len(self._quotes)

    def stream(self, dataset: DatasetType) -> Iterator[OddsUpdate]:
        """Yield each quote once replay time reaches its `observed_at`.

        Honours the clock throughout: pausing blocks between yields,
        seeking resumes from the new position, and restarting replays from
        the beginning. A `seek` or `restart` while waiting discards the
        pending quote and re-derives the next one from the new position,
        so a control takes effect immediately rather than after whatever
        was already in flight.

        Quotes sharing one `observed_at` -- a book's three prices normally
        do -- are consecutive after the sort, and `wait_until` returns
        immediately for an instant already reached, so a complete book
        arrives together rather than one price per clock tick.

        Raises:
            ProviderUnavailableError: If `dataset` is not streamable here.
        """
        self._require_streamable(dataset)

        generation = self._clock.generation
        cursor = self._cursor_for(self._clock.position)

        while True:
            # Re-derive *before* waiting, never after. Waiting first would
            # advance the position toward a quote chosen against the old
            # position, so a backwards seek would be overshot by the very
            # wait meant to honour it.
            if self._clock.generation != generation:
                generation = self._clock.generation
                cursor = self._cursor_for(self._clock.position)

            if cursor >= len(self._quotes):
                return

            quote = self._quotes[cursor]
            if not self._clock.wait_until(quote.observed_at):
                continue

            yield OddsUpdate(quote=quote)
            cursor += 1

    def publish_to(self, bus: EventBus, dataset: DatasetType = DatasetType.MATCH_ODDS_LIVE) -> int:
        """Drive `stream` into `bus`, publishing each update on `Topic.ODDS`.

        The bridge between the provider (which yields) and the bus (which
        fans out). Kept here rather than in `EventBus` so the bus stays
        ignorant of providers entirely -- it fans out events, and does not
        know what produces them.

        Returns:
            How many updates were published.
        """
        published = 0
        for update in self.stream(dataset):
            bus.publish(Topic.ODDS, update, occurred_at=update.observed_at)
            published += 1
        return published

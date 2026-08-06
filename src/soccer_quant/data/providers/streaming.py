"""The push counterpart to `ports.DataProvider` (ADR-0012).

`DataProvider` is pull and batch: `fetch_raw` then `parse`. Nothing in it
can express "a price just moved", which is what an `EVENT_STREAM` dataset
(`ports.UpdatePattern.EVENT_STREAM`) actually is. This module adds the
narrow Protocol for providers that push.

It is a *second* Protocol rather than two more methods on `DataProvider`
because adding `stream()` there would oblige every existing pull adapter
-- football-data.co.uk, Understat, FPL, Open-Meteo, ClubElo -- to
implement or stub a method none of them can serve. It does not reopen
ADR-0008: that ADR rejected splitting the port by *domain*, and this
splits by *transport*. One vendor stays one object with one credential and
one rate-limit budget; a Betfair adapter is one class implementing both
Protocols.

What crosses this port is a validated canonical `OddsQuote`, not a raw
frame. A real vendor adapter still writes the raw frame to Bronze and runs
it through validation *inside* its own `stream` implementation, exactly as
an ingest does -- Bronze remains the only audit anchor (§2), and this port
does not enforce it. Publishing without writing Bronze violates that rule
rather than exploiting a gap here.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Protocol, runtime_checkable

from soccer_quant.data.providers.ports import DatasetType
from soccer_quant.streaming.events import OddsUpdate


@runtime_checkable
class StreamingDataProvider(Protocol):
    """A provider that pushes observations as they occur.

    Deliberately tiny. Playback controls (play, pause, seek, speed) are
    *not* here: a real venue feed has none, and a port implying otherwise
    would be describing the replay rather than the contract every provider
    shares. A consumer written against this Protocol cannot tell a replay
    from a live feed, which is the entire point.
    """

    @property
    def provider_id(self) -> str:
        """Stable identifier, as `DataProvider.provider_id` -- and subject
        to the same rule: it appears in every `SourceRef`, so renaming it
        orphans the provenance of everything ingested under it."""

    @property
    def streamed_datasets(self) -> frozenset[DatasetType]:
        """Which datasets this provider can push.

        Separate from `DataProvider.supported_datasets` because a vendor
        may serve a dataset one way and not the other -- historical odds
        by download, live odds by socket. Where a vendor serves both, the
        two sets overlap on that dataset.
        """

    def stream(self, dataset: DatasetType) -> Iterator[OddsUpdate]:
        """Yield observations in non-decreasing event-time order.

        Ordering is part of the contract, not an implementation detail:
        every consumer -- the pricing loop's point-in-time reads, a
        terminal's odds chart -- assumes an observation is never followed
        by an earlier one. A provider that cannot guarantee it must buffer
        and order before yielding.

        The iterator is the pacing boundary. A replay blocks between
        yields to honour its clock; a real feed blocks on its socket.
        Either way the consumer's loop is identical.

        Raises:
            ProviderUnavailableError: If `dataset` is not in
                `streamed_datasets`.
        """

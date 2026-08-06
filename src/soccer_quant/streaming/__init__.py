"""Push-based event streaming: the bus every live consumer subscribes to,
the replay clock, and the stream-fed odds book. See ADR-0012.

Depends on `core/` and `data/schemas/` only -- never on `pricing/`,
`risk/`, or `models/`. The layers that publish events depend on this
package, not the reverse, so that adding a producer never requires
touching the transport.
"""

from __future__ import annotations

from soccer_quant.streaming.book import LiveOddsBook
from soccer_quant.streaming.clock import ClockState, PlaybackSpeed, ReplayClock
from soccer_quant.streaming.events import (
    DeliveryFailure,
    EventBus,
    Handler,
    OddsUpdate,
    StreamEvent,
    Subscription,
    Topic,
)

__all__ = [
    "ClockState",
    "DeliveryFailure",
    "EventBus",
    "Handler",
    "LiveOddsBook",
    "OddsUpdate",
    "PlaybackSpeed",
    "ReplayClock",
    "StreamEvent",
    "Subscription",
    "Topic",
]

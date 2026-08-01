"""Logger acquisition.

A thin, typed wrapper around ``structlog.get_logger`` so call sites depend
on ``soccer_quant.logging`` rather than importing ``structlog`` directly.
This keeps the third-party logging library an implementation detail behind
one module boundary — consistent with the provider-agnostic-adapter
philosophy in docs/ARCHITECTURE.md §5.2, applied here to infrastructure
rather than data vendors: if we ever needed to swap the logging backend,
every call site stays untouched.
"""

from __future__ import annotations

from typing import cast

import structlog


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a structured logger bound to `name`.

    Args:
        name: Conventionally the caller's ``__name__``, so log records carry
            their originating module — mirrors stdlib `logging.getLogger`
            usage, which keeps this familiar to anyone who has used the
            standard library logger.

    Returns:
        A bound logger. Fields passed as keyword arguments to its logging
        methods (e.g. ``logger.info("match_ingested", match_id=123)``) are
        emitted as structured fields, not interpolated into the message
        string — always prefer that over f-string messages so the fields
        remain queryable after the fact.
    """
    # structlog.get_logger's own return type is `Any` (it's a lazy proxy
    # whose concrete type depends on runtime configure() calls) — but we
    # fix `wrapper_class=structlog.stdlib.BoundLogger` in configure_logging,
    # so the cast documents a guarantee this module actually establishes,
    # rather than papering over a genuinely unknown type.
    return cast(structlog.stdlib.BoundLogger, structlog.get_logger(name))

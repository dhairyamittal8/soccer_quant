"""Structured logging configuration.

We standardize on JSON-structured logs (via ``structlog``) rather than plain
text for one reason: this platform's pipelines (ingest, build-features,
train, backtest, price-live) are meant to be diagnosable after the fact from
logs alone, per docs/ARCHITECTURE.md §10. Free-text logs are fine to read in
a terminal in the moment; they are painful to query later when you need to
answer "show me every WARNING from provider X across the last week of
ingestion runs." Structured fields make that a filter, not a grep-and-guess
exercise.

``structlog`` is layered on top of the stdlib ``logging`` module (not used
standalone) so that third-party libraries which log via ``logging`` — and
soccer_quant will eventually depend on several that do — are captured with
the same processor pipeline and output format, rather than producing a
second, inconsistent log stream.
"""

from __future__ import annotations

import logging
import sys
from typing import Literal

import structlog

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
LogFormat = Literal["json", "console"]

_CONFIGURED = False


def configure_logging(
    *,
    level: LogLevel = "INFO",
    log_format: LogFormat = "json",
) -> None:
    """Configure process-wide structured logging.

    Must be called exactly once, as early as possible in any entry point
    (CLI command, pipeline script, test session bootstrap) — before any
    module-level ``get_logger()`` call actually emits output. Calling it
    more than once is a no-op after the first call, rather than an error,
    because test suites and interactive sessions commonly re-import entry
    modules; failing loudly on the second call would make the logging setup
    itself a source of import-order bugs.

    Args:
        level: Minimum level emitted process-wide. ``DEBUG`` is intentionally
            never the default even in development, because the data and
            model layers will eventually log per-record details that are
            useful only when actively debugging ingestion — defaulting to
            that verbosity would make ``INFO``-level operational logs
            unreadable.
        log_format: ``"json"`` for machine-parseable structured output
            (production, CI). ``"console"`` for human-readable colored
            output (local interactive development). The two are functionally
            equivalent in *content* — the same fields are emitted either
            way — only the rendering differs, so switching between them
            never changes what information is available.
    """
    global _CONFIGURED
    if _CONFIGURED:
        return

    # Shared processor chain: every log record, whether it originated from
    # structlog or from stdlib `logging` (used by third-party dependencies),
    # passes through these before rendering. Order matters — context and
    # level must be merged before the final renderer sees the event.
    shared_processors: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    renderer: structlog.typing.Processor
    if log_format == "json":
        renderer = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer()

    structlog.configure(
        processors=[
            *shared_processors,
            # Decides whether this event should be routed through stdlib
            # `logging` formatting machinery; kept as the boundary between
            # structlog-native and stdlib-originated records.
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        # foreign_pre_chain applies to records that entered via stdlib
        # `logging` (e.g. a dependency calling `logging.getLogger(...)`),
        # so those records get the same timestamp/level/context fields as
        # structlog-native ones before reaching the same renderer.
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
    )

    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers = [handler]
    root_logger.setLevel(level)

    _CONFIGURED = True


def reset_logging_configuration() -> None:
    """Undo `configure_logging` so a subsequent call re-configures from scratch.

    Exists solely for test isolation: pytest runs many entry points that
    each call `configure_logging` in the same process, and without this,
    only the first test's format/level choice would ever take effect.
    Production code should never need to call this.
    """
    global _CONFIGURED
    _CONFIGURED = False
    logging.getLogger().handlers = []
    structlog.reset_defaults()

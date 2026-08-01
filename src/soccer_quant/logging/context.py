"""Run-scoped logging context (correlation IDs).

Every pipeline invocation (an ingestion run, a training run, a backtest)
should be traceable end to end through logs by a single identifier, per
docs/ARCHITECTURE.md §10. We use ``structlog``'s context-variable binding
rather than passing a ``run_id`` parameter through every function signature
in the call stack: threading an identifier explicitly through dozens of
functions whose actual job has nothing to do with logging is exactly the
kind of incidental complexity structured-logging context vars exist to
avoid. Context variables are also async- and thread-safe by construction,
which a module-level global would not be.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import structlog

_RUN_ID_KEY = "run_id"


@contextmanager
def run_context(run_id: str | None = None) -> Iterator[str]:
    """Bind a run/correlation ID to all logs emitted within this context.

    Args:
        run_id: Identifier to bind. If omitted, a new UUID4 is generated —
            the common case for a fresh pipeline invocation, where nothing
            upstream has already minted an ID to propagate.

    Yields:
        The run ID that was bound, so callers that generated one can record
        it (e.g. in a model registry entry) without re-deriving it.

    Example:
        >>> with run_context() as run_id:
        ...     logger.info("pipeline_started")  # emits with run_id=<uuid>
    """
    resolved_run_id = run_id if run_id is not None else str(uuid.uuid4())
    with structlog.contextvars.bound_contextvars(**{_RUN_ID_KEY: resolved_run_id}):
        yield resolved_run_id

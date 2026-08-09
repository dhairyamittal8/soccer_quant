"""The one `MetricsSink` implementation for now: structured logging.

Mirrors `ADR-0006`'s `SecretsProvider` (environment-variable-only to
start) and M13's `ExperimentTracker`/`ModelRegistry` (Postgres-only to
start) -- one real implementation behind the Protocol, not a placeholder,
with a second backend (Prometheus, StatsD) added later as a new class
implementing `monitoring.ports.MetricsSink`, never a change to a caller.
"""

from __future__ import annotations

from collections.abc import Mapping

from soccer_quant.logging import get_logger

_logger = get_logger(__name__)


class LoggingMetricsSink:
    """Emits every metric as one structured log event via
    `soccer_quant.logging` -- queryable in any log aggregator today,
    without this codebase taking on a metrics-backend dependency before
    one is actually needed (`docs/ARCHITECTURE.md` §10's own deferral)."""

    def emit(self, name: str, value: float, *, tags: Mapping[str, str]) -> None:
        _logger.info("metric_emitted", metric=name, value=value, **tags)

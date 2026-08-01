"""Structured, correlation-ID-aware logging for soccer_quant.

Usage:
    from soccer_quant.logging import configure_logging, get_logger, run_context

    configure_logging(level="INFO", log_format="json")  # once, at entry point
    logger = get_logger(__name__)

    with run_context() as run_id:
        logger.info("pipeline_started", pipeline="ingest")

See docs/ARCHITECTURE.md §10 for the design rationale.
"""

from __future__ import annotations

from soccer_quant.logging.config import (
    LogFormat,
    LogLevel,
    configure_logging,
    reset_logging_configuration,
)
from soccer_quant.logging.context import run_context
from soccer_quant.logging.logger import get_logger

__all__ = [
    "LogFormat",
    "LogLevel",
    "configure_logging",
    "get_logger",
    "reset_logging_configuration",
    "run_context",
]

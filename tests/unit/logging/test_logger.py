"""Tests for soccer_quant.logging.logger.

Uses real configured output (see test_context.py's docstring for why
`structlog.testing.capture_logs()` is the wrong tool here) rather than
`capture_logs`, since the behavior under test — the logger name reaching
the emitted record — is itself produced by a processor that helper
disables.
"""

from __future__ import annotations

import json

import pytest

from soccer_quant.logging.config import configure_logging
from soccer_quant.logging.logger import get_logger


def test_get_logger_binds_the_given_name(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="INFO", log_format="json")

    get_logger("soccer_quant.data.ingestion").info("event")

    record = json.loads(capsys.readouterr().out.strip())
    assert record["logger"] == "soccer_quant.data.ingestion"


def test_get_logger_without_name_still_returns_a_working_logger(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(level="INFO", log_format="json")

    get_logger().info("event")

    record = json.loads(capsys.readouterr().out.strip())
    assert record["event"] == "event"

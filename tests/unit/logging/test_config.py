"""Tests for soccer_quant.logging.config.

These tests care about two things a logging setup can get wrong silently:
idempotency (calling configure_logging twice must not double-attach
handlers, which would duplicate every log line) and that the chosen format
actually changes the wire format of output, not just an internal flag.
"""

from __future__ import annotations

import json
import logging

import pytest
import structlog

from soccer_quant.logging.config import configure_logging

# `_reset_logging` (autouse) comes from tests/unit/logging/conftest.py and
# applies to every test in this file automatically.


def test_configure_logging_attaches_exactly_one_handler() -> None:
    configure_logging(level="INFO", log_format="json")

    assert len(logging.getLogger().handlers) == 1


def test_configure_logging_is_idempotent() -> None:
    configure_logging(level="INFO", log_format="json")
    configure_logging(level="DEBUG", log_format="console")  # second call: no-op

    # If the second call had taken effect, the level would be DEBUG and a
    # second handler would have been attached; neither happened.
    assert len(logging.getLogger().handlers) == 1
    assert logging.getLogger().level == logging.INFO


def test_json_format_emits_parseable_json(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="INFO", log_format="json")
    structlog.get_logger("test").info("something_happened", match_id=42)

    output = capsys.readouterr().out.strip()
    payload = json.loads(output)  # raises if not valid JSON

    assert payload["event"] == "something_happened"
    assert payload["match_id"] == 42
    assert payload["level"] == "info"


def test_console_format_does_not_emit_json(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="INFO", log_format="console")
    structlog.get_logger("test").info("something_happened")

    output = capsys.readouterr().out.strip()

    with pytest.raises(json.JSONDecodeError):
        json.loads(output)
    assert "something_happened" in output


def test_level_filters_below_threshold(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="WARNING", log_format="json")
    logger = structlog.get_logger("test")

    logger.info("should_be_filtered")
    logger.warning("should_appear")

    output = capsys.readouterr().out
    assert "should_be_filtered" not in output
    assert "should_appear" in output

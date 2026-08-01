"""Tests for soccer_quant.logging.context.

The behavior that actually matters here — the reason run_context exists at
all — is that a run_id set inside the context reaches log records emitted
by code that has no idea run_context exists (no run_id parameter passed
down), and disappears again once the context exits.

We drive real `configure_logging` + JSON output through `capsys` here
rather than `structlog.testing.capture_logs()`: that helper clears the
entire configured processor chain for its duration (see its docstring),
which would strip out exactly the context-var-merging processor this
module's behavior depends on — it's the wrong tool for testing context
propagation specifically.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
import structlog

from soccer_quant.logging.config import configure_logging
from soccer_quant.logging.context import run_context


def _log_lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    out = capsys.readouterr().out.strip()
    return [json.loads(line) for line in out.splitlines()]


def test_run_context_generates_a_uuid_when_none_given() -> None:
    with run_context() as run_id:
        assert uuid.UUID(run_id)  # raises ValueError if not a valid UUID


def test_run_context_uses_provided_run_id() -> None:
    with run_context("explicit-id-123") as run_id:
        assert run_id == "explicit-id-123"


def test_run_id_reaches_logs_emitted_inside_the_context(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(level="INFO", log_format="json")

    with run_context("run-abc"):
        structlog.get_logger("test").info("did_a_thing")

    [record] = _log_lines(capsys)
    assert record["run_id"] == "run-abc"


def test_run_id_does_not_leak_outside_the_context(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="INFO", log_format="json")

    with run_context("run-xyz"):
        pass
    structlog.get_logger("test").info("outside_context")

    [record] = _log_lines(capsys)
    assert "run_id" not in record


def test_nested_contexts_restore_the_outer_run_id(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="INFO", log_format="json")

    with run_context("outer"):
        with run_context("inner"):
            structlog.get_logger("test").info("inside_inner")
        structlog.get_logger("test").info("back_in_outer")

    inner_record, outer_record = _log_lines(capsys)
    assert inner_record["run_id"] == "inner"
    assert outer_record["run_id"] == "outer"

"""Shared fixtures for soccer_quant.logging tests.

Logging configuration is process-global by design (see
`configure_logging`'s docstring) — every test module under this directory
that calls `configure_logging` needs the same reset-before-and-after
treatment, or one test's configuration leaks into the next regardless of
which file each test lives in.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from soccer_quant.logging.config import reset_logging_configuration


@pytest.fixture(autouse=True)
def _reset_logging() -> Iterator[None]:
    reset_logging_configuration()
    yield
    reset_logging_configuration()

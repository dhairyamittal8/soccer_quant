"""Tests for soccer_quant.config.environment."""

from __future__ import annotations

import pytest

from soccer_quant.config.environment import Environment, resolve_environment


def test_defaults_to_dev_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOCCER_QUANT_ENVIRONMENT", raising=False)

    assert resolve_environment() == Environment.DEV


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        ("dev", Environment.DEV),
        ("test", Environment.TEST),
        ("prod", Environment.PROD),
        # Case-insensitive: operators typing SOCCER_QUANT_ENVIRONMENT=PROD in
        # a shell shouldn't be tripped up by casing.
        ("PROD", Environment.PROD),
        ("Test", Environment.TEST),
    ],
)
def test_resolves_recognized_values(
    monkeypatch: pytest.MonkeyPatch, raw_value: str, expected: Environment
) -> None:
    monkeypatch.setenv("SOCCER_QUANT_ENVIRONMENT", raw_value)

    assert resolve_environment() == expected


def test_raises_on_unrecognized_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOCCER_QUANT_ENVIRONMENT", "staging")

    with pytest.raises(ValueError, match="Invalid SOCCER_QUANT_ENVIRONMENT"):
        resolve_environment()

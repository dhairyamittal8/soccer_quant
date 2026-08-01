"""Layered application configuration: defaults, per-environment YAML, and env vars.

Usage:
    from soccer_quant.config import load_settings

    settings = load_settings()
    configure_logging(level=settings.logging.level, log_format=settings.logging.format)

See docs/ARCHITECTURE.md §10 for the design rationale and
`soccer_quant.config.settings` for the precedence rules.
"""

from __future__ import annotations

from soccer_quant.config.environment import Environment, resolve_environment
from soccer_quant.config.settings import (
    DatabaseSettings,
    LoggingSettings,
    Settings,
    StorageSettings,
    load_settings,
)

__all__ = [
    "DatabaseSettings",
    "Environment",
    "LoggingSettings",
    "Settings",
    "StorageSettings",
    "load_settings",
    "resolve_environment",
]

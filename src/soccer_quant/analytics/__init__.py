"""DuckDB SQL analytics over the walk-forward study (see `sql/README.md`)."""

from soccer_quant.analytics.db import (
    AnalyticsTables,
    Check,
    build_tables,
    connect,
    kelly_stakes,
    run_query,
    validate,
)

__all__ = [
    "AnalyticsTables",
    "Check",
    "build_tables",
    "connect",
    "kelly_stakes",
    "run_query",
    "validate",
]

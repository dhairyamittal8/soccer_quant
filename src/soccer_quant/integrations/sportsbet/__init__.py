"""sports-betting (georgedouzas/sports-betting) integration. Optional extra.

Install with `uv sync --extra sportsbet`. This package is the only place
allowed to import `sportsbet`, and `sportsbet.execution`, `sportsbet.mcp`
and `sportsbet.cli` are banned everywhere (ADR-0016,
`scripts/check_third_party_boundaries.py`).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from importlib.util import find_spec

from soccer_quant.arbforge.models.history import HistoricalMatch
from soccer_quant.arbforge.models.walkforward import Predictor

PREFIX = "sportsbet_"


def available() -> bool:
    return find_spec("sportsbet") is not None


def predictor_factories(
    all_matches: Sequence[HistoricalMatch],
) -> dict[str, Callable[[], Predictor]]:
    """Factories for the `sportsbet_*` models. Raises a clear error if the
    optional extra isn't installed."""
    if not available():
        raise ModuleNotFoundError(
            "sportsbet_* models need the optional extra: uv sync --extra sportsbet"
        )
    from soccer_quant.integrations.sportsbet.bettors import predictor_factories as factories

    return factories(all_matches)


__all__ = ["PREFIX", "available", "predictor_factories"]

"""Convert ArbForge `HistoricalMatch` rows into sports-betting's X / Y / O frames.

sports-betting's conventions (from its `DataLoader.extract_train_data`):

- `X` has a UTC `DatetimeIndex` named `date`, plus the columns `league`,
  `division`, `year`, `home_team`, `away_team` and any numeric features.
- `Y` has columns `<market>__postplay__0min` with 0/1 outcomes.
- `O` has columns `<odds_type>__<market>__preplay__0min` holding decimal
  odds, from exactly **one** odds type per frame (sports-betting enforces it).

Features are ArbForge's own **as-of** features (`models.features`), so the
same leakage guarantees apply to sports-betting's models as to ours. Odds
use soft books only (`history.SOFT_BOOKS`; Pinnacle is reference-only):
`market_average` (default) or `market_maximum`, as in sports-betting's
own loaders.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from statistics import fmean
from typing import Any

import pandas as pd

from soccer_quant.arbforge.models.features import FEATURE_NAMES
from soccer_quant.arbforge.models.history import SOFT_BOOKS, HistoricalMatch

MARKETS_1X2 = ("home_win", "draw", "away_win")
ODDS_TYPES = ("market_average", "market_maximum")
DEFAULT_ODDS_TYPE = "market_average"
"""sports-betting accepts exactly one odds provider per `O` frame."""


def _odds_col(odds_type: str, market: str) -> str:
    return f"{odds_type}__{market}__preplay__0min"


def _target_col(market: str) -> str:
    return f"{market}__postplay__0min"


def to_frames(
    matches: Sequence[HistoricalMatch],
    features: Mapping[str, Mapping[str, float]],
    *,
    odds_type: str = DEFAULT_ODDS_TYPE,
) -> tuple[Any, Any, Any]:
    """(X, Y, O) DataFrames, row-aligned with `matches`. `O` holds one odds
    type: `market_average` (mean soft-book price) or `market_maximum` (best)."""
    if odds_type not in ODDS_TYPES:
        raise ValueError(f"odds_type must be one of {ODDS_TYPES}, got {odds_type!r}")
    index = pd.DatetimeIndex([m.kickoff for m in matches], name="date")
    x_rows = []
    y_rows = []
    o_rows = []
    for m in matches:
        x_rows.append(
            {
                "league": m.league,
                "division": 1,
                "year": m.season,
                "home_team": m.home,
                "away_team": m.away,
                **{name: features[m.match_id][name] for name in FEATURE_NAMES},
            }
        )
        idx = m.outcome_index
        y_rows.append({_target_col(mk): float(i == idx) for i, mk in enumerate(MARKETS_1X2)})
        soft = [t for book, t in m.pre_1x2.items() if book in SOFT_BOOKS]
        row: dict[str, float] = {}
        for i, mk in enumerate(MARKETS_1X2):
            prices = [float(t[i]) for t in soft]
            if not prices:
                row[_odds_col(odds_type, mk)] = float("nan")
            elif odds_type == "market_average":
                row[_odds_col(odds_type, mk)] = fmean(prices)
            else:
                row[_odds_col(odds_type, mk)] = max(prices)
        o_rows.append(row)
    return (
        pd.DataFrame(x_rows, index=index),
        pd.DataFrame(y_rows, index=index),
        pd.DataFrame(o_rows, index=index),
    )

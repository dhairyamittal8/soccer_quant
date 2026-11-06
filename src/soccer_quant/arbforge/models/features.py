"""As-of pre-match features for the LightGBM model.

One sequential pass over chronologically ordered matches. Each match's
features are read **before** that match updates any state (shift-before-
aggregate, per the `time-series-sports` skill), so a match's features never
contain its own result. Missing history stays `NaN` (LightGBM handles it)
and is never filled with 0.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from collections.abc import Sequence
from datetime import datetime

from soccer_quant.arbforge.models.elo import EloConfig, pre_match_elo_diffs
from soccer_quant.arbforge.models.history import HistoricalMatch

FORM_WINDOW = 5

FEATURE_NAMES: tuple[str, ...] = (
    "elo_diff",
    "home_ppg5",
    "away_ppg5",
    "home_gf5",
    "home_ga5",
    "away_gf5",
    "away_ga5",
    "home_rest_days",
    "away_rest_days",
)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else math.nan


def pre_match_features(
    matches: Sequence[HistoricalMatch], elo: EloConfig | None = None
) -> dict[str, dict[str, float]]:
    """`match_id` mapped to its feature dict, computed strictly as-of kickoff."""
    diffs = pre_match_elo_diffs(matches, elo)
    form: dict[tuple[str, str], deque[tuple[int, int, int]]] = defaultdict(
        lambda: deque(maxlen=FORM_WINDOW)
    )
    last_played: dict[tuple[str, str], datetime] = {}
    out: dict[str, dict[str, float]] = {}
    for m, diff in zip(matches, diffs, strict=True):
        hk, ak = (m.league, m.home), (m.league, m.away)
        feats = {"elo_diff": diff}
        for side, key in (("home", hk), ("away", ak)):
            hist = form[key]
            feats[f"{side}_ppg5"] = _mean([p for p, _, _ in hist])
            feats[f"{side}_gf5"] = _mean([gf for _, gf, _ in hist])
            feats[f"{side}_ga5"] = _mean([ga for _, _, ga in hist])
            prev = last_played.get(key)
            feats[f"{side}_rest_days"] = (
                (m.kickoff - prev).total_seconds() / 86400 if prev else math.nan
            )
        out[m.match_id] = feats
        # Update state only after the features were read.
        hp = 3 if m.home_goals > m.away_goals else 1 if m.home_goals == m.away_goals else 0
        ap = 3 if hp == 0 else 1 if hp == 1 else 0
        form[hk].append((hp, m.home_goals, m.away_goals))
        form[ak].append((ap, m.away_goals, m.home_goals))
        last_played[hk] = last_played[ak] = m.kickoff
    return out

"""Sequential, as-of Elo with home advantage and margin of victory.

This is the self-updating rating the repo's `models/elo/` stub was reserved
for. It follows the `ratings-strength-models` skill: both teams'
**pre-match** ratings are recorded before either is updated, so an Elo
difference for match *i* uses only matches before *i*. Ratings regress
toward the mean between seasons (`carryover`).

Ratings are converted to 1X2 probabilities by the repo's ordinal-logit
`models.elo_baseline.fit`, fit on the **training fold's** pre-match
differences only (see `walkforward`).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from soccer_quant.arbforge.models.history import HistoricalMatch


@dataclass(frozen=True, slots=True)
class EloConfig:
    k: float = 20.0
    home_advantage: float = 65.0
    initial: float = 1500.0
    carryover: float = 0.8
    """Fraction of a team's deviation from `initial` kept into a new season."""


def _mov_multiplier(goal_diff: int) -> float:
    """Diminishing margin-of-victory multiplier (World Football Elo style)."""
    return 1.0 if goal_diff <= 1 else math.log(goal_diff) + 1.0


def pre_match_elo_diffs(
    matches: Sequence[HistoricalMatch], config: EloConfig | None = None
) -> list[float]:
    """For each match (chronological input required), the home-adjusted
    pre-match difference `(home + home_advantage) - away`."""
    config = config or EloConfig()
    for prev, cur in pairwise(matches):
        if cur.kickoff < prev.kickoff:
            raise ValueError("matches must be in chronological order")
    ratings: dict[tuple[str, str], float] = defaultdict(lambda: config.initial)
    season_of: dict[str, int] = {}
    diffs: list[float] = []
    for m in matches:
        if season_of.get(m.league) not in (None, m.season):
            for key in [k for k in ratings if k[0] == m.league]:
                ratings[key] = config.initial + config.carryover * (ratings[key] - config.initial)
        season_of[m.league] = m.season
        hk, ak = (m.league, m.home), (m.league, m.away)
        diff = ratings[hk] + config.home_advantage - ratings[ak]
        diffs.append(diff)
        expected_home = 1.0 / (1.0 + 10 ** (-diff / 400.0))
        actual_home = (
            1.0 if m.home_goals > m.away_goals else 0.5 if m.home_goals == m.away_goals else 0.0
        )
        change = (
            config.k
            * _mov_multiplier(abs(m.home_goals - m.away_goals))
            * (actual_home - expected_home)
        )
        ratings[hk] += change
        ratings[ak] -= change
    return diffs

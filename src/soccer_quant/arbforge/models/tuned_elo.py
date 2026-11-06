"""Elo with nested walk-forward hyperparameter selection (`elo_tuned`).

At the first block of each test season S:

1. Inner fold: for each grid config (K, home advantage, carryover), fit the
   ordinal logit on seasons < S-1 and score log loss on season S-1, the last
   training season.
2. Choose the config with the lowest inner log loss.
3. Fit the ordinal logit for that config on all seasons < S, and predict S.

Elo differences are sequential and as-of by construction, and the ordinal
logit is refit only on history before each block. Season S never influences
the choice (the `validation-design` skill's nested-tuning rule).
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from soccer_quant.arbforge.models.elo import EloConfig, pre_match_elo_diffs
from soccer_quant.arbforge.models.history import HistoricalMatch
from soccer_quant.arbforge.models.walkforward import Probs
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models import elo_baseline

_SELECTIONS = (MatchWinnerSelection.HOME, MatchWinnerSelection.DRAW, MatchWinnerSelection.AWAY)

GRID: tuple[EloConfig, ...] = tuple(
    EloConfig(k=k, home_advantage=h, carryover=c)
    for k, h, c in itertools.product((10.0, 20.0, 35.0), (40.0, 65.0, 90.0), (0.6, 0.85))
)


def _logloss(
    params: elo_baseline.EloBaselineParameters, rows: Sequence[tuple[float, int]]
) -> float:
    total = 0.0
    for diff, y in rows:
        p = params.predict(diff)
        total -= math.log(max((p.home, p.draw, p.away)[y], 1e-15))
    return total / len(rows)


@dataclass
class TunedEloModel:
    all_matches: Sequence[HistoricalMatch]
    grid: Sequence[EloConfig] = GRID
    name: str = "elo_tuned"
    chosen: dict[int, EloConfig] = field(init=False, default_factory=dict)
    """Test season to the config selected for it (for reporting)."""
    _diffs: dict[EloConfig, dict[str, float]] = field(init=False, default_factory=dict)

    def _diff_map(self, config: EloConfig) -> dict[str, float]:
        if config not in self._diffs:
            diffs = pre_match_elo_diffs(self.all_matches, config)
            self._diffs[config] = {
                m.match_id: d for m, d in zip(self.all_matches, diffs, strict=True)
            }
        return self._diffs[config]

    def _select(self, history: Sequence[HistoricalMatch], season: int) -> EloConfig | None:
        prior = sorted({m.season for m in history if m.season < season})
        if len(prior) < 2:
            return None
        inner_test = prior[-1]
        fit_rows = [m for m in history if m.season < inner_test]
        val_rows = [m for m in history if m.season == inner_test]
        best: tuple[float, EloConfig] | None = None
        for config in self.grid:
            dm = self._diff_map(config)
            params = elo_baseline.fit(
                [(dm[m.match_id], _SELECTIONS[m.outcome_index]) for m in fit_rows]
            )
            score = _logloss(params, [(dm[m.match_id], m.outcome_index) for m in val_rows])
            if best is None or score < best[0]:
                best = (score, config)
        return None if best is None else best[1]

    def predict(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Probs | None]:
        if not targets:
            return []
        season = min(t.season for t in targets)
        if season not in self.chosen:
            config = self._select(history, season)
            if config is None:
                return [None for _ in targets]
            self.chosen[season] = config
        dm = self._diff_map(self.chosen[season])
        params = elo_baseline.fit([(dm[m.match_id], _SELECTIONS[m.outcome_index]) for m in history])
        out: list[Probs | None] = []
        for m in targets:
            p = params.predict(dm[m.match_id])
            out.append((p.home, p.draw, p.away))
        return out

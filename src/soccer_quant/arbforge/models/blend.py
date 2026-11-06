"""Market-anchored blend: log-linear pooling of a model with Pinnacle.

    p_blend(i) ∝ p_model(i)^a · p_market(i)^b,   a, b >= 0

This is the standard way a modest model adds value against a sharp market.
The market carries most of the information, and the model contributes only
where it has shown out-of-sample skill. The weights are fit by maximum
likelihood on the base model's **out-of-sample** predictions:

- predictions this blend saw the base model make in earlier walk-forward
  blocks (each one made with history strictly before its block), plus
- a warm-up over the most recent training season, run on a **separate**
  base instance in weekly blocks, so the main instance's refit caches never
  see time run backwards.

Only predictions for matches with `kickoff < block start` are used to fit
(a, b) for that block. With too few such rows (< `min_fit_rows`) the blend
falls back to the market price. In other words: no evidence means trust the
market.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import minimize

from soccer_quant.arbforge.models.history import HistoricalMatch
from soccer_quant.arbforge.models.walkforward import Predictor, Probs, market_probs, weekly_blocks

_EPS = 1e-12


def pool(model: Probs, market: Probs, a: float, b: float) -> Probs:
    logits = [
        a * math.log(max(m, _EPS)) + b * math.log(max(k, _EPS))
        for m, k in zip(model, market, strict=True)
    ]
    top = max(logits)
    exps = [math.exp(v - top) for v in logits]
    total = sum(exps)
    h, d, w = (e / total for e in exps)
    return (h, d, w)


def fit_weights(rows: Sequence[tuple[Probs, Probs, int]]) -> tuple[float, float]:
    """MLE of (a, b) >= 0 over (model, market, outcome_index) rows."""
    lm = np.log(np.clip(np.array([r[0] for r in rows]), _EPS, 1.0))
    lk = np.log(np.clip(np.array([r[1] for r in rows]), _EPS, 1.0))
    y = np.array([r[2] for r in rows])
    idx = np.arange(len(rows))

    def nll(theta: np.ndarray) -> float:
        a, b = theta
        z = a * lm + b * lk
        z = z - z.max(axis=1, keepdims=True)
        logp = z - np.log(np.exp(z).sum(axis=1, keepdims=True))
        return float(-logp[idx, y].mean())

    res = minimize(nll, x0=np.array([0.2, 1.0]), bounds=[(0.0, 5.0), (0.0, 5.0)], method="L-BFGS-B")
    a, b = (float(v) for v in res.x)
    return a, b


@dataclass
class BlendModel:
    base_factory: Callable[[], Predictor]
    name: str
    min_fit_rows: int = 150
    _base: Predictor | None = field(init=False, default=None)
    _oos: dict[str, tuple[float, Probs, Probs, int]] = field(init=False, default_factory=dict)
    """match_id -> (kickoff timestamp, model probs, market probs, outcome)."""
    _warmed_for: int | None = field(init=False, default=None)
    last_weights: tuple[float, float] | None = field(init=False, default=None)

    def _record(self, matches: Sequence[HistoricalMatch], preds: Sequence[Probs | None]) -> None:
        for m, p in zip(matches, preds, strict=True):
            market = market_probs(m)
            if p is not None and market is not None:
                self._oos[m.match_id] = (m.kickoff.timestamp(), p, market, m.outcome_index)

    def _warm_up(self, history: Sequence[HistoricalMatch], season: int) -> None:
        prior = sorted({m.season for m in history if m.season < season})
        if not prior:
            return
        last = [m for m in history if m.season == prior[-1]]
        kickoffs = [m.kickoff for m in history]
        warm = self.base_factory()
        for block in weekly_blocks(last):
            cut = bisect.bisect_left(kickoffs, block[0].kickoff)
            self._record(block, warm.predict(history[:cut], block))

    def predict(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Probs | None]:
        if not targets:
            return []
        if self._base is None:
            self._base = self.base_factory()
        season = min(t.season for t in targets)
        if self._warmed_for is None:
            self._warm_up(history, season)
            self._warmed_for = season
        base_preds = self._base.predict(history, targets)
        start = min(t.kickoff for t in targets).timestamp()
        fit_rows = [(p, k, y) for ts, p, k, y in self._oos.values() if ts < start]
        weights = fit_weights(fit_rows) if len(fit_rows) >= self.min_fit_rows else None
        self.last_weights = weights
        out: list[Probs | None] = []
        for m, p in zip(targets, base_preds, strict=True):
            market = market_probs(m)
            if market is None:
                out.append(None)
            elif p is None or weights is None:
                out.append(market)
            else:
                out.append(pool(p, market, *weights))
        # Record only after predicting, so a block never fits on itself.
        self._record(targets, base_preds)
        return out

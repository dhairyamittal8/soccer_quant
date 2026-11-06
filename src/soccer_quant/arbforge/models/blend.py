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


def fit_calibration(rows: Sequence[tuple[Probs, int]]) -> tuple[float, float, float]:
    """Multiclass Platt (temperature + per-class bias, home bias fixed at 0)
    by MLE: p_cal ∝ exp(t·log p + bias)."""
    lp = np.log(np.clip(np.array([r[0] for r in rows]), _EPS, 1.0))
    y = np.array([r[1] for r in rows])
    idx = np.arange(len(rows))

    def nll(theta: np.ndarray) -> float:
        t, bd, ba = theta
        z = t * lp + np.array([0.0, bd, ba])
        z = z - z.max(axis=1, keepdims=True)
        logp = z - np.log(np.exp(z).sum(axis=1, keepdims=True))
        return float(-logp[idx, y].mean())

    res = minimize(
        nll,
        x0=np.array([1.0, 0.0, 0.0]),
        bounds=[(0.05, 5.0), (-3.0, 3.0), (-3.0, 3.0)],
        method="L-BFGS-B",
    )
    t, bd, ba = (float(v) for v in res.x)
    return t, bd, ba


def calibrate(p: Probs, params: tuple[float, float, float]) -> Probs:
    t, bd, ba = params
    logits = [t * math.log(max(v, _EPS)) + b for v, b in zip(p, (0.0, bd, ba), strict=True)]
    top = max(logits)
    exps = [math.exp(v - top) for v in logits]
    total = sum(exps)
    h, d, a = (e / total for e in exps)
    return (h, d, a)


@dataclass
class BlendModel:
    """See the module docstring. Subclasses override `_fit`/`_apply`/`_fallback`."""

    base_factory: Callable[[], Predictor]
    name: str
    min_fit_rows: int = 150
    _base: Predictor | None = field(init=False, default=None)
    _oos: dict[str, tuple[float, Probs, Probs | None, int]] = field(
        init=False, default_factory=dict
    )
    """match_id -> (kickoff timestamp, model probs, market probs or None, outcome)."""
    _warmed: bool = field(init=False, default=False)
    last_params: tuple[float, ...] | None = field(init=False, default=None)

    # --- hooks -------------------------------------------------------------
    def _fit(self, rows: Sequence[tuple[Probs, Probs | None, int]]) -> tuple[float, ...] | None:
        usable = [(p, k, y) for p, k, y in rows if k is not None]
        if len(usable) < self.min_fit_rows:
            return None
        return fit_weights(usable)

    def _apply(self, p: Probs, market: Probs | None, params: tuple[float, ...]) -> Probs | None:
        if market is None:
            return None
        a, b = params
        return pool(p, market, a, b)

    def _fallback(self, p: Probs | None, market: Probs | None) -> Probs | None:
        del p  # hook signature: the blend's fallback is the market alone
        return market

    # --- machinery ---------------------------------------------------------
    def _record(self, matches: Sequence[HistoricalMatch], preds: Sequence[Probs | None]) -> None:
        for m, p in zip(matches, preds, strict=True):
            if p is not None:
                self._oos[m.match_id] = (m.kickoff.timestamp(), p, market_probs(m), m.outcome_index)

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
        if not self._warmed:
            self._warm_up(history, min(t.season for t in targets))
            self._warmed = True
        base_preds = self._base.predict(history, targets)
        start = min(t.kickoff for t in targets).timestamp()
        params = self._fit([(p, k, y) for ts, p, k, y in self._oos.values() if ts < start])
        self.last_params = params
        out: list[Probs | None] = []
        for m, p in zip(targets, base_preds, strict=True):
            market = market_probs(m)
            if p is None or params is None:
                out.append(self._fallback(p, market))
            else:
                out.append(self._apply(p, market, params))
        # Record only after predicting, so a block never fits on itself.
        self._record(targets, base_preds)
        return out


@dataclass
class CalibratedModel(BlendModel):
    """Multiclass Platt calibration of a base model, fit on the same
    out-of-sample rows (calibration-check skill: never fit on the test fold).
    Without enough evidence it returns the raw model probabilities."""

    def _fit(self, rows: Sequence[tuple[Probs, Probs | None, int]]) -> tuple[float, ...] | None:
        if len(rows) < self.min_fit_rows:
            return None
        return fit_calibration([(p, y) for p, _, y in rows])

    def _apply(self, p: Probs, market: Probs | None, params: tuple[float, ...]) -> Probs | None:
        del market  # hook signature: calibration ignores the market
        t, bd, ba = params
        return calibrate(p, (t, bd, ba))

    def _fallback(self, p: Probs | None, market: Probs | None) -> Probs | None:
        del market
        return p

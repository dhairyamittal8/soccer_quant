"""The trust gate (CLAUDE.md hard rule 3): a model must beat naive baselines
in a walk-forward backtest before its edges are presented as actionable.

Required checks (all must pass):

- `beats_constant_log_loss`: pooled log loss below the constant
  (training-frequency) baseline's, on identical rows.
- `beats_constant_majority_folds`: below it on a strict majority of folds,
  so one lucky season can't carry the result.
- `enough_bets`: at least `min_bets` staked bets in the betting replay.
  A small sample is a fail, not a pass.
- `positive_clv`: mean CLV against the Pinnacle no-vig close is > 0. Prices
  that beat the close are the most reliable early signal of real edge.
- `clv_significant`: that mean is significantly > 0 (one-sided t-test) at
  `alpha / trials`, with Bonferroni correction for every strategy tested in
  the same run. Testing many strategies must not manufacture a winner.
- `beats_naive_betting_roi`: replay ROI above the `favourite_flat` baseline.

Informational only: `beats_market_log_loss`. Beating Pinnacle's own
probabilities is the real long-run bar for a betting model, but requiring it
outright would make the gate a formality nobody passes, so it is reported
rather than required.
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from scipy.stats import t as student_t

from soccer_quant.arbforge.backtest.replay import StrategyResult
from soccer_quant.arbforge.db import to_iso
from soccer_quant.arbforge.models.report import ModelReport

REQUIRED_CHECKS = (
    "beats_constant_log_loss",
    "beats_constant_majority_folds",
    "enough_bets",
    "positive_clv",
    "clv_significant",
    "beats_naive_betting_roi",
)


@dataclass(frozen=True, slots=True)
class ClvTest:
    n: int
    mean: float | None
    t: float | None
    p_value: float
    alpha: float
    """Bonferroni-adjusted threshold: `alpha / trials`."""


def clv_t_test(strategy: StrategyResult, *, trials: int = 1, alpha: float = 0.05) -> ClvTest:
    """One-sided t-test that mean per-bet CLV > 0, against a Bonferroni-
    adjusted threshold. Every strategy evaluated in the same backtest run is
    a trial, so testing more strategies makes passing harder: one of ten
    strategies clearing p < 0.05 by luck is expected
    (`ml4t-backtest-overfitting` skill)."""
    if trials < 1:
        raise ValueError("trials must be >= 1")
    values = [b.clv for b in strategy.bets if b.clv is not None]
    adjusted = alpha / trials
    n = len(values)
    if n < 3:
        return ClvTest(n, None, None, 1.0, adjusted)
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    if var == 0:
        return ClvTest(n, mean, None, 0.0 if mean > 0 else 1.0, adjusted)
    t = mean / math.sqrt(var / n)
    p_value = float(student_t.sf(t, df=n - 1))
    return ClvTest(n, mean, t, p_value, adjusted)


@dataclass(frozen=True, slots=True)
class GateResult:
    model: str
    passed: bool
    checks: dict[str, bool]
    details: dict[str, Any] = field(default_factory=dict)


def evaluate_gate(
    model: str,
    reports: dict[str, ModelReport],
    strategy: StrategyResult,
    baseline: StrategyResult,
    *,
    min_bets: int = 100,
    synthetic: bool = False,
    trials: int = 1,
    alpha: float = 0.05,
) -> GateResult:
    """`model` must be a key in `reports`. The constant and market baselines
    are read from `reports` too, when present."""
    mine = reports[model]
    const = reports["constant"]
    clv_test = clv_t_test(strategy, trials=trials, alpha=alpha)
    folds = sorted(set(mine.by_fold) & set(const.by_fold))
    fold_wins = sum(mine.by_fold[f].log_loss < const.by_fold[f].log_loss for f in folds)
    checks = {
        "beats_constant_log_loss": mine.pooled.log_loss < const.pooled.log_loss,
        "beats_constant_majority_folds": bool(folds) and fold_wins * 2 > len(folds),
        "enough_bets": strategy.n_bets >= min_bets,
        "positive_clv": (strategy.avg_clv or 0.0) > 0.0,
        "clv_significant": clv_test.p_value < clv_test.alpha,
        "beats_naive_betting_roi": (
            strategy.roi is not None and (baseline.roi is None or strategy.roi > baseline.roi)
        ),
    }
    market = reports.get("market")
    details: dict[str, Any] = {
        "synthetic_data": synthetic,
        "log_loss": mine.pooled.log_loss,
        "constant_log_loss": const.pooled.log_loss,
        "market_log_loss": market.pooled.log_loss if market else None,
        "beats_market_log_loss": (
            mine.pooled.log_loss < market.pooled.log_loss if market and model != "market" else None
        ),
        "brier": mine.pooled.brier,
        "ece": mine.pooled.ece,
        "folds": {
            str(f): {"log_loss": mine.by_fold[f].log_loss, "constant": const.by_fold[f].log_loss}
            for f in folds
        },
        "betting": strategy.summary(),
        "baseline_betting": baseline.summary(),
        "min_bets": min_bets,
        "clv_t_test": {
            "n": clv_test.n,
            "mean": clv_test.mean,
            "t": clv_test.t,
            "p_value": clv_test.p_value,
            "alpha": clv_test.alpha,
            "trials": trials,
        },
    }
    passed = all(checks[c] for c in REQUIRED_CHECKS) and not synthetic
    return GateResult(model=model, passed=passed, checks=checks, details=details)


def record_gate(conn: sqlite3.Connection, result: GateResult, *, now: datetime) -> int:
    """Append a gate result. A result from synthetic data is refused, because
    synthetic data can never make a model trusted."""
    if result.details.get("synthetic_data"):
        raise ValueError("refusing to record a gate result computed on synthetic data")
    report = {"checks": result.checks, **result.details}
    with conn:
        cur = conn.execute(
            """INSERT INTO model_gate_results (evaluated_at, model_name, passed, report_json)
               VALUES (?,?,?,?)""",
            (to_iso(now), result.model, int(result.passed), json.dumps(report, default=str)),
        )
    assert cur.lastrowid is not None
    return cur.lastrowid

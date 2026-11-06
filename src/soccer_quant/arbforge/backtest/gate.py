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
- `beats_naive_betting_roi`: replay ROI above the `favourite_flat` baseline.

Informational only: `beats_market_log_loss`. Beating Pinnacle's own
probabilities is the real long-run bar for a betting model, but requiring it
outright would make the gate a formality nobody passes, so it is reported
rather than required.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from soccer_quant.arbforge.backtest.replay import StrategyResult
from soccer_quant.arbforge.db import to_iso
from soccer_quant.arbforge.models.report import ModelReport

REQUIRED_CHECKS = (
    "beats_constant_log_loss",
    "beats_constant_majority_folds",
    "enough_bets",
    "positive_clv",
    "beats_naive_betting_roi",
)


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
) -> GateResult:
    """`model` must be a key in `reports`. The constant and market baselines
    are read from `reports` too, when present."""
    mine = reports[model]
    const = reports["constant"]
    folds = sorted(set(mine.by_fold) & set(const.by_fold))
    fold_wins = sum(mine.by_fold[f].log_loss < const.by_fold[f].log_loss for f in folds)
    checks = {
        "beats_constant_log_loss": mine.pooled.log_loss < const.pooled.log_loss,
        "beats_constant_majority_folds": bool(folds) and fold_wins * 2 > len(folds),
        "enough_bets": strategy.n_bets >= min_bets,
        "positive_clv": (strategy.avg_clv or 0.0) > 0.0,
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

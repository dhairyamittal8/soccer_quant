"""Probability-quality metrics for walk-forward results.

Per model and per fold: log loss (the primary metric, per the
`validation-design` skill's metric lock), multiclass Brier, RPS (using the
repo's `models.metrics.ranked_probability_score`), accuracy, and calibration
(one-vs-rest reliability bins pooled over H/D/A, with ECE). Bin counts are
always reported, because an empty or sparse bin is not evidence.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from soccer_quant.arbforge.models.walkforward import EvalRow, Probs, WalkForwardResult
from soccer_quant.models.metrics import ranked_probability_score

_EPS = 1e-15


@dataclass(frozen=True, slots=True)
class CalibrationBin:
    lower: float
    upper: float
    n: int
    mean_predicted: float
    observed_rate: float


@dataclass(frozen=True, slots=True)
class Metrics:
    n: int
    log_loss: float
    brier: float
    rps: float
    accuracy: float
    ece: float
    calibration: tuple[CalibrationBin, ...]


def _actual_one_hot(row: EvalRow) -> tuple[float, float, float]:
    idx = row.match.outcome_index
    return (1.0 if idx == 0 else 0.0, 1.0 if idx == 1 else 0.0, 1.0 if idx == 2 else 0.0)


def calibration_bins(
    pairs: Sequence[tuple[float, float]], bins: int = 10
) -> tuple[tuple[CalibrationBin, ...], float]:
    """Equal-width reliability bins over (predicted, actual 0/1) pairs, plus ECE."""
    table: list[CalibrationBin] = []
    n = len(pairs)
    ece = 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        members = [(p, y) for p, y in pairs if lo <= p < hi or (b == bins - 1 and p == 1.0)]
        if not members:
            continue
        mean_p = sum(p for p, _ in members) / len(members)
        rate = sum(y for _, y in members) / len(members)
        ece += len(members) / n * abs(rate - mean_p)
        table.append(CalibrationBin(lo, hi, len(members), mean_p, rate))
    return tuple(table), ece


def compute_metrics(rows: Sequence[EvalRow], model: str) -> Metrics:
    if not rows:
        raise ValueError("no rows to score")
    ll = brier = rps = 0.0
    correct = 0
    pairs: list[tuple[float, float]] = []
    for row in rows:
        p: Probs = row.probs[model]
        y = _actual_one_hot(row)
        idx = row.match.outcome_index
        ll -= math.log(min(max(p[idx], _EPS), 1 - _EPS))
        brier += sum((pi - yi) ** 2 for pi, yi in zip(p, y, strict=True))
        # RPS ordering is (away, draw, home); our triple is (home, draw, away).
        rps += ranked_probability_score((p[2], p[1], p[0]), 2 - idx)
        correct += int(max(range(3), key=lambda i: p[i]) == idx)
        pairs.extend(zip(p, y, strict=True))
    n = len(rows)
    table, ece = calibration_bins(pairs)
    return Metrics(
        n=n,
        log_loss=ll / n,
        brier=brier / n,
        rps=rps / n,
        accuracy=correct / n,
        ece=ece,
        calibration=table,
    )


@dataclass(frozen=True, slots=True)
class ModelReport:
    model: str
    pooled: Metrics
    by_fold: dict[int, Metrics]


def evaluate(result: WalkForwardResult) -> dict[str, ModelReport]:
    out: dict[str, ModelReport] = {}
    for model in result.model_names:
        by_fold = {
            fold: compute_metrics([r for r in result.rows if r.fold == fold], model)
            for fold in result.folds
            if any(r.fold == fold for r in result.rows)
        }
        out[model] = ModelReport(model, compute_metrics(result.rows, model), by_fold)
    return out

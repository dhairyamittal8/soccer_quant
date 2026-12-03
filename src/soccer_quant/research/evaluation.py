"""Proper scoring rules, paired bootstrap confidence intervals, and calibration.

All vectorized over an (n, 3) probability matrix in (home, draw, away) order
and an integer outcome vector (0=home, 1=draw, 2=away). `ranked_probability_score`
here is pinned to `models.metrics.ranked_probability_score` by the unit tests.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

OUTCOME_INDEX = {"H": 0, "D": 1, "A": 2}
_FLOOR = 1e-12


def outcome_indices(results: pd.Series) -> np.ndarray:
    return results.map(OUTCOME_INDEX).to_numpy(dtype=np.int64)


def log_loss(probs: np.ndarray, actual: np.ndarray) -> np.ndarray:
    return np.asarray(-np.log(np.maximum(probs[np.arange(len(actual)), actual], _FLOOR)))


def brier(probs: np.ndarray, actual: np.ndarray) -> np.ndarray:
    onehot = np.eye(probs.shape[1])[actual]
    return np.asarray(np.sum((probs - onehot) ** 2, axis=1))


def ranked_probability_score(probs: np.ndarray, actual: np.ndarray) -> np.ndarray:
    """RPS with categories ordered away < draw < home, matching
    `MatchWinnerProbabilities.ordered_for_rps`."""
    ordered = probs[:, ::-1]
    onehot = np.eye(3)[2 - actual]
    cum_diff = np.cumsum(ordered, axis=1)[:, :-1] - np.cumsum(onehot, axis=1)[:, :-1]
    return np.asarray(np.sum(cum_diff**2, axis=1) / 2.0)


@dataclass(frozen=True, slots=True)
class Score:
    log_loss: float
    brier: float
    rps: float
    accuracy: float
    n: int


def score(probs: np.ndarray, actual: np.ndarray) -> Score:
    return Score(
        log_loss=float(log_loss(probs, actual).mean()),
        brier=float(brier(probs, actual).mean()),
        rps=float(ranked_probability_score(probs, actual).mean()),
        accuracy=float((probs.argmax(axis=1) == actual).mean()),
        n=len(actual),
    )


def paired_bootstrap(
    per_match_a: np.ndarray,
    per_match_b: np.ndarray,
    groups: np.ndarray,
    *,
    n_resamples: int = 2000,
    seed: int = 0,
) -> tuple[float, float, float]:
    """Mean of (a - b) and its 95% CI, resampling whole `groups` (e.g.
    matchweeks) so correlated same-day results are not treated as independent."""
    rng = np.random.default_rng(seed)
    diff = per_match_a - per_match_b
    labels, inverse = np.unique(groups, return_inverse=True)
    sums = np.bincount(inverse, weights=diff, minlength=len(labels))
    counts = np.bincount(inverse, minlength=len(labels)).astype(float)
    draws = rng.integers(0, len(labels), size=(n_resamples, len(labels)))
    means = sums[draws].sum(axis=1) / counts[draws].sum(axis=1)
    low, high = np.percentile(means, [2.5, 97.5])
    return float(diff.mean()), float(low), float(high)


def calibration_table(probs: np.ndarray, actual: np.ndarray, bins: int = 10) -> pd.DataFrame:
    """Reliability data pooled over all three outcomes: predicted vs observed
    frequency per probability bin."""
    flat_p = probs.ravel()
    flat_y = (np.eye(3)[actual]).ravel()
    edges = np.linspace(0.0, 1.0, bins + 1)
    which = np.clip(np.digitize(flat_p, edges) - 1, 0, bins - 1)
    frame = pd.DataFrame({"bin": which, "p": flat_p, "y": flat_y})
    table = frame.groupby("bin").agg(
        predicted=("p", "mean"), observed=("y", "mean"), n=("y", "size")
    )
    return table.reset_index(drop=True)


def expected_calibration_error(probs: np.ndarray, actual: np.ndarray, bins: int = 10) -> float:
    table = calibration_table(probs, actual, bins)
    weights = table["n"] / table["n"].sum()
    return float((weights * (table["predicted"] - table["observed"]).abs()).sum())

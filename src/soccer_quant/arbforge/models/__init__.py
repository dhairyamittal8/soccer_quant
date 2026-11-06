"""1X2 models for ArbForge: Elo, Poisson, Dixon-Coles and LightGBM baselines,
evaluated walk-forward against constant and market baselines.

The heavy lifting reuses the repo's existing model code (`models.poisson`,
`models.dixon_coles`, `models.elo_baseline`, `models.gbm`,
`models.scoreline_matrix`). This package adds football-data.co.uk history
loading, a sequential as-of Elo, as-of features, and the leakage-safe
walk-forward runner.
"""

from __future__ import annotations

from soccer_quant.arbforge.models.elo import EloConfig, pre_match_elo_diffs
from soccer_quant.arbforge.models.features import FEATURE_NAMES, pre_match_features
from soccer_quant.arbforge.models.history import (
    SHARP_BOOK,
    SOFT_BOOKS,
    HistoricalMatch,
    LoadReport,
    load_csvs,
    parse_rows,
)
from soccer_quant.arbforge.models.report import (
    CalibrationBin,
    Metrics,
    ModelReport,
    calibration_bins,
    compute_metrics,
    evaluate,
)
from soccer_quant.arbforge.models.walkforward import (
    EvalRow,
    Predictor,
    Probs,
    WalkForwardResult,
    default_predictors,
    market_probs,
    run_walk_forward,
)

__all__ = [
    "FEATURE_NAMES",
    "SHARP_BOOK",
    "SOFT_BOOKS",
    "CalibrationBin",
    "EloConfig",
    "EvalRow",
    "HistoricalMatch",
    "LoadReport",
    "Metrics",
    "ModelReport",
    "Predictor",
    "Probs",
    "WalkForwardResult",
    "calibration_bins",
    "compute_metrics",
    "default_predictors",
    "evaluate",
    "load_csvs",
    "market_probs",
    "parse_rows",
    "pre_match_elo_diffs",
    "pre_match_features",
    "run_walk_forward",
]

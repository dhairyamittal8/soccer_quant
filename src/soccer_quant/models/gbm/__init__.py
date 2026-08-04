"""LightGBM model over engineered features. See `dataset.py` for the
feature engineering pipeline (M9 commit 1) that joins the Feature Store's
team- and fixture-scoped definitions into one training/prediction row per
fixture, and `model.py` for the 3-class Match Winner classifier trained
on its output (M9 commit 2).
"""

from __future__ import annotations

from soccer_quant.models.gbm.dataset import (
    FeatureSource,
    TrainingFrame,
    TrainingRow,
    build_training_frame,
)
from soccer_quant.models.gbm.model import LightGBMMatchWinnerModel, fit

__all__ = [
    "FeatureSource",
    "LightGBMMatchWinnerModel",
    "TrainingFrame",
    "TrainingRow",
    "build_training_frame",
    "fit",
]

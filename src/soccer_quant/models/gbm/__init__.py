"""LightGBM model over engineered features. See `dataset.py` for the
feature engineering pipeline (M9 commit 1) that joins the Feature Store's
team- and fixture-scoped definitions into one training/prediction row per
fixture; the model itself lands in a later M9 commit.
"""

from __future__ import annotations

from soccer_quant.models.gbm.dataset import (
    FeatureSource,
    TrainingFrame,
    TrainingRow,
    build_training_frame,
)

__all__ = [
    "FeatureSource",
    "TrainingFrame",
    "TrainingRow",
    "build_training_frame",
]

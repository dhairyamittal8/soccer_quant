"""LightGBM Match Winner classifier: gradient-boosted trees over the
engineered feature matrix `dataset.build_training_frame` assembles.

docs/ARCHITECTURE.md §6: "gradient-boosted trees over engineered features
(form, rest days, injuries, referee tendencies, etc.), capturing nonlinear
interactions the parametric models can't." Unlike `models.poisson`/
`models.dixon_coles`/`models.bayesian`, which fit a goal-scoring-rate model
and derive Match Winner probabilities through `scoreline_matrix.build`,
LightGBM predicts the three-way outcome directly -- there is no
expected-goals intermediate to build one from, so `predict` returns
`MatchWinnerProbabilities` straight from the model, the same interface
shape `elo_baseline.EloBaselineParameters.predict` already uses for
exactly the same reason (a rating-difference input, not a goal rate).

Trained via LightGBM's core `Dataset`/`Booster` API (`lgb.train`) rather
than its scikit-learn-compatible wrapper (`lightgbm.sklearn
.LGBMClassifier`): the wrapper exists to make LightGBM interchangeable
with scikit-learn's own estimators, a compatibility surface this project
has no other user of and does not otherwise depend on scikit-learn for.
The lower-level API is also the one every other iteratively-fit model in
this codebase uses directly (`scipy.optimize` for Dixon-Coles/the Elo
baseline, PyMC's own sampler for the Bayesian model) rather than through
a third library's abstraction over it.

**Not calibration in the M10 sense.** The multiclass `objective`'s softmax
output is a valid probability triple (each in `[0, 1]`, summing to 1 to
within floating-point precision) by construction -- that is what "Output
... Home/Draw/Away probabilities" requires, and is checked by
`MatchWinnerProbabilities`'s own construction-time validation. It is not
the isotonic-regression/Platt-scaling recalibration `ARCHITECTURE.md` §6
describes for the *ensemble* ("combines the above via calibrated
stacking/blending... on held-out data") -- that combines multiple models'
raw output after the fact and is M10's own commit, not this one's;
building it here would be M9 quietly doing M10's job
(`docs/ROADMAP.md`'s general rule 2). How calibrated this model's raw
probabilities actually are is a question M9's own evaluation commit
answers empirically, through the same M5 backtest harness M6 and M8's
models are already judged by, not a property this module manufactures.

Reproducibility: `deterministic=True` plus `force_row_wise=True` (the
pairing LightGBM's own documentation recommends for it to take effect) and
a fixed `seed`, mirroring the "same input, same output" bar every other
`fit` in this codebase already meets (`dixon_coles.fit`'s deterministic
optimizer start, `bayesian.fit`'s `random_seed`).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

import lightgbm as lgb
import numpy as np
from numpy.typing import NDArray

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models.gbm.dataset import TrainingFrame
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities

_CLASS_ORDER: tuple[MatchWinnerSelection, ...] = (
    MatchWinnerSelection.HOME,
    MatchWinnerSelection.DRAW,
    MatchWinnerSelection.AWAY,
)
"""Fixed label-encoding order: class index 0 is HOME, 1 is DRAW, 2 is AWAY.
Used identically at both training (encoding `TrainingRow.label`) and
prediction (decoding the Booster's per-class output column) time, so
nothing downstream needs to know this ordering exists as long as it goes
through `fit`/`predict` rather than the raw `Booster`.
"""

_CLASS_INDEX: Mapping[MatchWinnerSelection, int] = {
    selection: index for index, selection in enumerate(_CLASS_ORDER)
}

_DEFAULT_NUM_BOOST_ROUND = 200
_DEFAULT_NUM_LEAVES = 31
_DEFAULT_LEARNING_RATE = 0.05
_DEFAULT_MIN_DATA_IN_LEAF = 20
"""LightGBM's own defaults for `num_leaves` and `min_data_in_leaf`;
`num_boost_round`/`learning_rate` set to a slower-but-steadier pairing than
the library's own single-round-heavy default, since a season-scale
training set (a few hundred to a few thousand rows) is small by gradient-
boosting standards and prone to overfitting at a high learning rate. Every
value is a `fit` keyword, not hardcoded -- see `_DEFAULT_MIN_DATA_IN_LEAF`
in particular, which a test on a much smaller synthetic dataset must lower
to let the model split at all.
"""

_PROBABILITY_CLAMP = 1e-9
"""How far outside `[0, 1]` a `Booster` prediction is tolerated before
`predict` clamps it back in.

Softmax output should already lie in `[0, 1]` and sum to 1, but LightGBM's
C++ core computes it in a different floating-point path than Python's own
arithmetic verifies it in, so a value can land a few ULPs outside the
closed interval (e.g. `1.0000000000000002`). `MatchWinnerProbabilities`'s
own `__post_init__` would reject that as a modelling error; clamping here
is recognising it as roundoff instead, the same role `models.evaluation
._MIN_PREDICTED_PROBABILITY` plays for a probability that legitimately
underflows to exactly 0.0.
"""


@dataclass(frozen=True, slots=True)
class LightGBMMatchWinnerModel:
    """A fitted LightGBM Match Winner classifier: the trained `Booster`
    plus the feature column order it was trained on.

    `feature_names` is kept alongside the `Booster` rather than trusted to
    match the caller's own dict ordering at predict time -- `predict`
    builds its input row from this order explicitly, so passing `features`
    with a different key order (or extra keys the model was never trained
    on) cannot silently misalign a value with the wrong column.
    """

    booster: lgb.Booster
    feature_names: tuple[str, ...]

    def predict(self, features: Mapping[str, float]) -> MatchWinnerProbabilities:
        """Match Winner probabilities for one fixture's engineered feature
        row -- typically one `TrainingRow.features` from `dataset
        .build_training_frame`'s output.

        A column in `feature_names` missing from `features` is treated as
        `NaN`, the same "nothing computable" value `build_training_frame`
        itself would have produced -- LightGBM's own missing-value handling
        (learned per-split at training time) is what resolves it, not a
        fallback this method invents.
        """
        row: NDArray[np.float64] = np.array(
            [[features.get(name, math.nan) for name in self.feature_names]]
        )
        raw = self.booster.predict(row)
        probabilities = np.asarray(raw)[0]
        clamped = np.clip(probabilities, 0.0, 1.0)

        return MatchWinnerProbabilities(
            home=float(clamped[_CLASS_INDEX[MatchWinnerSelection.HOME]]),
            draw=float(clamped[_CLASS_INDEX[MatchWinnerSelection.DRAW]]),
            away=float(clamped[_CLASS_INDEX[MatchWinnerSelection.AWAY]]),
        )


def fit(
    frame: TrainingFrame,
    *,
    num_boost_round: int = _DEFAULT_NUM_BOOST_ROUND,
    num_leaves: int = _DEFAULT_NUM_LEAVES,
    learning_rate: float = _DEFAULT_LEARNING_RATE,
    min_data_in_leaf: int = _DEFAULT_MIN_DATA_IN_LEAF,
    seed: int = 42,
) -> LightGBMMatchWinnerModel:
    """Train a 3-class Match Winner classifier on `frame`'s labelled rows.

    Args:
        frame: Typically `dataset.build_training_frame`'s own output,
            built against finished fixtures so every row has a label.
            Rows with `label is None` (no result known as of the frame's
            `as_of`) are excluded from training -- present in the frame
            because the same builder call also serves genuine
            prediction-time rows, not because this function has any use
            for an unlabelled one.
        num_boost_round: Boosting iterations.
        num_leaves: Maximum leaves per tree.
        learning_rate: Shrinkage applied to each boosting iteration.
        min_data_in_leaf: Minimum samples a leaf must have to be split
            into. Lower this on a small (e.g. synthetic test) dataset, or
            every tree stays a single unsplit leaf.
        seed: Seeds LightGBM's sampler for a reproducible fit given the
            same `frame` and configuration.

    Returns:
        The fitted `LightGBMMatchWinnerModel`.

    Raises:
        DomainError: If `frame` has no labelled rows.
    """
    labelled = [row for row in frame.rows if row.label is not None]
    if not labelled:
        raise DomainError("cannot fit a LightGBM model with no labelled rows")

    features: NDArray[np.float64] = np.array(
        [[row.features[name] for name in frame.feature_names] for row in labelled]
    )
    labels: NDArray[np.int64] = np.array(
        [_CLASS_INDEX[row.label] for row in labelled if row.label is not None]
    )

    dataset = lgb.Dataset(
        features,
        label=labels,
        feature_name=list(frame.feature_names),
        free_raw_data=False,
    )
    params = {
        "objective": "multiclass",
        "num_class": len(_CLASS_ORDER),
        "num_leaves": num_leaves,
        "learning_rate": learning_rate,
        "min_data_in_leaf": min_data_in_leaf,
        "seed": seed,
        "deterministic": True,
        "force_row_wise": True,
        "verbosity": -1,
    }
    booster = lgb.train(params, dataset, num_boost_round=num_boost_round)

    return LightGBMMatchWinnerModel(booster=booster, feature_names=frame.feature_names)

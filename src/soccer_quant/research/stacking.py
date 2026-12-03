"""Second-stage models, trained season by season on out-of-sample base output.

Every season `S` is predicted by models that have only seen seasons `< S`:

- **LightGBM** (`models.gbm`) learns from the base signals plus rolling form.
  Its training rows are base-model predictions that were themselves
  out-of-sample, so it never learns from a Dixon-Coles fit that already saw
  the outcome it is being trained to predict.
- **Stacking ensemble** (`models.ensemble`) combines the market's opening
  price, Dixon-Coles, Elo and LightGBM. It is fit only on seasons where
  LightGBM's own predictions were out-of-sample -- the three-window discipline
  `tests/integration/models/test_m10_evaluation_integration.py` spells out.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC
from typing import Literal

import numpy as np
import pandas as pd

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models import ensemble, gbm
from soccer_quant.models.gbm.dataset import TrainingFrame, TrainingRow
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities

_SELECTION = {
    "H": MatchWinnerSelection.HOME,
    "D": MatchWinnerSelection.DRAW,
    "A": MatchWinnerSelection.AWAY,
}

SOURCES: dict[str, tuple[str, str, str]] = {
    "market": ("p_open_H", "p_open_D", "p_open_A"),
    "dixon_coles": ("dc_H", "dc_D", "dc_A"),
    "elo": ("elo_H", "elo_D", "elo_A"),
    "lightgbm": ("gbm_H", "gbm_D", "gbm_A"),
    "closing_line": ("p_close_H", "p_close_D", "p_close_A"),
    "betfair": ("p_bfe_open_H", "p_bfe_open_D", "p_bfe_open_A"),
    "sharp": ("p_sharp_H", "p_sharp_D", "p_sharp_A"),
}
"""Ensemble inputs: name -> the (home, draw, away) probability columns."""

BASE_SOURCES: tuple[str, ...] = ("market", "dixon_coles", "elo", "lightgbm")
"""What the ensemble combines by default: everything known when the
pre-closing price is on offer. `closing_line` is used only by the study's
closing-line challenge, which asks whether the models add anything to
Pinnacle's final price."""

_FORM_STATS = ("gf", "ga", "sf", "sa", "stf", "sta", "pts")

FEATURES: tuple[str, ...] = (
    "p_open_H",
    "p_open_D",
    "p_open_A",
    "p_open_over",
    "open_overround",
    "dc_lam",
    "dc_mu",
    "dc_H",
    "dc_D",
    "dc_A",
    "dc_over",
    "elo_diff",
    "elo_home",
    "elo_away",
    *(f"{side}_{s}" for side in ("h", "a") for s in _FORM_STATS),
    *(f"diff_{s}" for s in _FORM_STATS),
    "h_rest",
    "a_rest",
    "tier",
)


def add_derived_features(table: pd.DataFrame) -> pd.DataFrame:
    table = table.copy()
    for s in _FORM_STATS:
        table[f"diff_{s}"] = table[f"h_{s}"] - table[f"a_{s}"]
    prices = table[["ps_open_H", "ps_open_D", "ps_open_A"]].to_numpy(dtype=float)
    table["open_overround"] = (1.0 / prices).sum(axis=1)
    return table


def _training_frame(rows: pd.DataFrame, *, labelled: bool) -> TrainingFrame:
    values = rows[list(FEATURES)].to_numpy(dtype=float)
    results = rows["result"].to_numpy()
    training_rows = tuple(
        TrainingRow(
            fixture_id=derive_canonical_id(EntityType.FIXTURE, str(idx)),
            features=dict(zip(FEATURES, (float(v) for v in values[i]), strict=True)),
            label=_SELECTION[results[i]] if labelled else None,
        )
        for i, idx in enumerate(rows.index)
    )
    as_of = pd.Timestamp(rows["date"].max()).to_pydatetime().replace(tzinfo=UTC)
    return TrainingFrame(as_of=as_of, feature_names=FEATURES, rows=training_rows)


def lightgbm_predictions(
    table: pd.DataFrame, *, first_train_season: int, first_predict_season: int
) -> pd.DataFrame:
    """Expanding-window LightGBM: for each season >= `first_predict_season`,
    train on seasons [`first_train_season`, season) and predict the season."""
    out = pd.DataFrame(np.nan, index=table.index, columns=["gbm_H", "gbm_D", "gbm_A"])
    usable = table["dc_H"].notna() & table["elo_H"].notna()
    seasons = sorted(s for s in table["season"].unique() if s >= first_predict_season)
    for season in seasons:
        train = table[usable & (table["season"] >= first_train_season) & (table["season"] < season)]
        target = table[usable & (table["season"] == season)]
        if train.empty or target.empty:
            continue
        model = gbm.fit(
            _training_frame(train, labelled=True),
            num_boost_round=250,
            num_leaves=15,
            learning_rate=0.03,
            min_data_in_leaf=200,
            seed=7,
        )
        matrix = target[list(FEATURES)].to_numpy(dtype=float)
        raw = np.clip(np.asarray(model.booster.predict(matrix)), 1e-9, 1.0)
        raw = raw / raw.sum(axis=1, keepdims=True)
        out.loc[target.index, ["gbm_H", "gbm_D", "gbm_A"]] = raw
    return out


def _probabilities(row: Sequence[float]) -> MatchWinnerProbabilities:
    h, d, a = (max(float(v), 0.0) for v in row)
    total = h + d + a
    return MatchWinnerProbabilities(home=h / total, draw=d / total, away=a / total)


def _has_sources(table: pd.DataFrame, sources: Sequence[str]) -> pd.Series:
    cols = [c for name in sources for c in SOURCES[name]]
    return table[cols].notna().all(axis=1)


def _by_source_rows(
    frame: pd.DataFrame, sources: Sequence[str]
) -> list[dict[str, MatchWinnerProbabilities]]:
    arrays = {name: frame[list(SOURCES[name])].to_numpy(dtype=float) for name in sources}
    return [{name: _probabilities(arrays[name][i]) for name in sources} for i in range(len(frame))]


Combiner = Literal["linear", "log_pool"]
FittedCombiner = ensemble.EnsembleParameters | ensemble.LogPoolParameters


def ensemble_predictions(
    table: pd.DataFrame,
    *,
    first_fit_season: int,
    first_predict_season: int,
    sources: Sequence[str] = BASE_SOURCES,
    combiner: Combiner = "linear",
    prefix: str = "ens",
) -> tuple[pd.DataFrame, dict[int, FittedCombiner]]:
    """Expanding-window stacking over `sources`, refit before each season.

    `combiner="linear"` is the platform's M10 `models.ensemble` stacker;
    `"log_pool"` is `models.ensemble.log_pool`.
    """
    cols = [f"{prefix}_H", f"{prefix}_D", f"{prefix}_A"]
    out = pd.DataFrame(np.nan, index=table.index, columns=cols)
    fitted: dict[int, FittedCombiner] = {}
    complete = _has_sources(table, sources)
    for season in sorted(s for s in table["season"].unique() if s >= first_predict_season):
        window = table[
            complete
            & (table["season"] >= first_fit_season)
            & (table["season"] < season)
            & table["result"].notna()
        ]
        target = table[complete & (table["season"] == season)]
        if window.empty or target.empty:
            continue
        observations = [
            ensemble.EnsembleObservation(by_source=by_source, actual=_SELECTION[str(result)])
            for by_source, result in zip(
                _by_source_rows(window, sources), window["result"], strict=True
            )
        ]
        params: FittedCombiner = (
            ensemble.log_pool.fit(observations)
            if combiner == "log_pool"
            else ensemble.fit(observations)
        )
        fitted[int(season)] = params
        predictions = [params.predict(by_source) for by_source in _by_source_rows(target, sources)]
        out.loc[target.index, cols] = np.array([(p.home, p.draw, p.away) for p in predictions])
    return out, fitted


def weights_table(fitted: dict[int, FittedCombiner]) -> pd.DataFrame:
    """Per-season combiner weights, for the report."""
    records: list[dict[str, object]] = []
    for season, params in sorted(fitted.items()):
        for name in params.source_names:
            if isinstance(params, ensemble.LogPoolParameters):
                records.append({"season": season, "source": name, "weight": params.weights[name]})
            else:
                w_home, w_draw, _ = params.weights[name]
                records.append(
                    {"season": season, "source": name, "w_home": w_home, "w_draw": w_draw}
                )
    return pd.DataFrame(records)

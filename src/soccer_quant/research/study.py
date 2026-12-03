"""The end-to-end walk-forward study: raw CSVs -> predictions -> scores -> bets.

Protocol, fixed before any test-season number was looked at:

| Seasons            | Role                                                        |
|--------------------|-------------------------------------------------------------|
| 2012-13            | Burn-in: Elo warm-up, first Dixon-Coles training window      |
| 2013-14 to 2014-15 | First out-of-sample base predictions; LightGBM training only |
| 2015-16            | First LightGBM out-of-sample season; first ensemble fit data |
| 2016-17 to 2018-19 | **Validation**: choose Dixon-Coles decay and bet thresholds  |
| 2019-20 to 2024-25 | **Test**: reported, never used for any choice                |

Every model is refit as time advances (Dixon-Coles weekly, everything else
before each season) and only ever sees matches that kicked off before the
one it is pricing.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from soccer_quant.research import betting, football_data, stacking, team_news, walkforward

FIRST_SEASON = 2012
VALIDATION_SEASONS: tuple[int, ...] = (2016, 2017, 2018)
TEST_SEASONS: tuple[int, ...] = (2019, 2020, 2021, 2022, 2023, 2024)
XI_CANDIDATES: tuple[float, ...] = (0.0012, 0.0018, 0.0030, 0.0050)
STRATEGY_GRID: tuple[betting.Strategy, ...] = tuple(
    betting.Strategy(min_edge, max_odds)
    for min_edge in (0.02, 0.04, 0.06, 0.08, 0.10)
    for max_odds in (3.0, 5.0, 10.0)
)

BETTING_MODEL = "Log-pool ensemble"

MODEL_COLUMNS: dict[str, tuple[str, str, str]] = {
    "Elo": ("elo_H", "elo_D", "elo_A"),
    "Dixon-Coles": ("dc_H", "dc_D", "dc_A"),
    "LightGBM": ("gbm_H", "gbm_D", "gbm_A"),
    "Linear stacking (M10)": ("ens_H", "ens_D", "ens_A"),
    "Log-pool ensemble": ("lp_H", "lp_D", "lp_A"),
    "Pinnacle opening": ("p_open_H", "p_open_D", "p_open_A"),
    "Pinnacle closing": ("p_close_H", "p_close_D", "p_close_A"),
    "Closing line + all models": ("cx_H", "cx_D", "cx_A"),
}


@dataclass
class StudyResult:
    table: pd.DataFrame
    xi: float
    xi_scores: dict[float, float]
    ensemble_weights: pd.DataFrame
    strategy: betting.Strategy
    strategy_grid: pd.DataFrame
    market_strategy: betting.Strategy
    market_strategy_grid: pd.DataFrame
    timings: dict[str, float] = field(default_factory=dict)
    closing_challenge_weights: pd.DataFrame = field(default_factory=pd.DataFrame)
    team_news: pd.DataFrame = field(default_factory=pd.DataFrame)
    """`research.team_news.evaluate` output; empty without an API-Football cache."""


def run(
    data_dir: Path,
    *,
    team_news_dir: Path | None = None,
    last_season: int = max(TEST_SEASONS),
    download: bool = True,
    log: Callable[[str], None] = print,
) -> StudyResult:
    timings: dict[str, float] = {}
    seasons = list(range(FIRST_SEASON, last_season + 1))
    codes = [league.code for league in football_data.LEAGUES]

    def stage(name: str, started: float) -> None:
        timings[name] = time.perf_counter() - started
        log(f"  {name:<28} {timings[name]:7.1f}s")

    t = time.perf_counter()
    if download:
        football_data.download(data_dir, codes, seasons)
    matches = football_data.load_matches(data_dir, codes, seasons)
    stage(f"load {len(matches):,} matches", t)

    t = time.perf_counter()
    elo = walkforward.compute_elo(matches)
    table = pd.concat(
        [
            matches,
            elo,
            walkforward.elo_probabilities(matches, elo),
            walkforward.compute_form(matches),
        ],
        axis=1,
    )
    stage("elo + form", t)

    t = time.perf_counter()
    xi, xi_scores = walkforward.select_xi(matches, XI_CANDIDATES, VALIDATION_SEASONS)
    stage(f"select xi -> {xi}", t)

    t = time.perf_counter()
    table = pd.concat(
        [table, walkforward.dixon_coles_predictions(matches, xi=xi, first_season=FIRST_SEASON + 1)],
        axis=1,
    )
    stage("dixon-coles walk-forward", t)

    t = time.perf_counter()
    table = stacking.add_derived_features(table)
    table = pd.concat(
        [
            table,
            stacking.lightgbm_predictions(
                table, first_train_season=FIRST_SEASON + 1, first_predict_season=FIRST_SEASON + 3
            ),
        ],
        axis=1,
    )
    stage("lightgbm expanding window", t)

    t = time.perf_counter()
    fit_from, predict_from = FIRST_SEASON + 3, min(VALIDATION_SEASONS)
    linear, _ = stacking.ensemble_predictions(
        table,
        first_fit_season=fit_from,
        first_predict_season=predict_from,
        combiner="linear",
        prefix="ens",
    )
    stage("linear stacking (M10)", t)
    t = time.perf_counter()
    pooled, fitted = stacking.ensemble_predictions(
        table,
        first_fit_season=fit_from,
        first_predict_season=predict_from,
        combiner="log_pool",
        prefix="lp",
    )
    challenge, challenge_fits = stacking.ensemble_predictions(
        table,
        first_fit_season=fit_from,
        first_predict_season=predict_from,
        sources=("closing_line", "dixon_coles", "elo", "lightgbm"),
        combiner="log_pool",
        prefix="cx",
    )
    table = pd.concat([table, linear, pooled, challenge], axis=1)
    stage("log-pool ensemble + closing challenge", t)

    t = time.perf_counter()
    validation = evaluable(table, VALIDATION_SEASONS)
    strategy, grid = betting.select_strategy(
        validation, MODEL_COLUMNS[BETTING_MODEL], STRATEGY_GRID
    )
    market_strategy, market_grid = betting.select_strategy(
        validation, MODEL_COLUMNS["Pinnacle opening"], STRATEGY_GRID
    )
    stage("strategy selection", t)

    news = pd.DataFrame()
    if team_news_dir is not None and team_news_dir.exists():
        t = time.perf_counter()
        news = team_news.evaluate(team_news_dir, table)
        stage("team news (API-Football)", t)

    return StudyResult(
        table=table,
        xi=xi,
        xi_scores=xi_scores,
        ensemble_weights=stacking.weights_table(fitted),
        closing_challenge_weights=stacking.weights_table(challenge_fits),
        strategy=strategy,
        strategy_grid=grid,
        market_strategy=market_strategy,
        market_strategy_grid=market_grid,
        timings=timings,
        team_news=news,
    )


def evaluable(table: pd.DataFrame, seasons: tuple[int, ...]) -> pd.DataFrame:
    """Rows in `seasons` where every model and both Pinnacle books are present
    -- the common set every number in the report is computed on."""
    needed = [c for cols in MODEL_COLUMNS.values() for c in cols]
    needed += [f"best_open_{o}" for o in betting.OUTCOMES]
    mask = table["season"].isin(seasons) & table[needed].notna().all(axis=1)
    return table[mask]


def week_groups(frame: pd.DataFrame) -> np.ndarray:
    dates = pd.to_datetime(frame["date"])
    return (dates - pd.to_timedelta(dates.dt.weekday, unit="D")).dt.strftime("%Y-%m-%d").to_numpy()

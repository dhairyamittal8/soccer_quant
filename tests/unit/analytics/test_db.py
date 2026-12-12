"""The DuckDB analytics layer on deterministic synthetic data.

No network and no football-data.co.uk files: every test builds a small,
seeded league programme (two leagues, three seasons, six teams each, one
match per team per round) and runs it through the same research code the
real study uses -- `add_fair_probabilities`, `compute_elo`, `select_bets`,
`kelly_path`, `summarize` -- before loading it into DuckDB.
"""

from __future__ import annotations

import pickle
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from soccer_quant.analytics import __main__ as cli
from soccer_quant.analytics import db
from soccer_quant.core.exceptions import DomainError
from soccer_quant.research import betting, football_data, study
from soccer_quant.research.walkforward import compute_elo

LEAGUES = ("E0", "SP1")
SEASONS = (2018, 2019, 2020)
TEAMS_PER_LEAGUE = 6
BOOKS = ("B365", "BW", "IW", "PS", "WH", "VC")
STRATEGY = betting.Strategy(min_edge=0.0, max_odds=10.0)


def _round_robin(teams: list[str]) -> list[list[tuple[str, str]]]:
    """Circle-method double round robin: every team plays once per round."""
    n = len(teams)
    rotation = list(teams)
    rounds = []
    for _ in range(n - 1):
        pairs = [(rotation[i], rotation[n - 1 - i]) for i in range(n // 2)]
        rounds.append(pairs)
        rotation = [rotation[0], rotation[-1], *rotation[1:-1]]
    return rounds + [[(away, home) for home, away in r] for r in rounds]


def _fair(strength_home: float, strength_away: float) -> np.ndarray:
    draw = 0.27
    home_share = 1.0 / (1.0 + np.exp(-(strength_home - strength_away + 0.25)))
    return np.array([(1 - draw) * home_share, draw, (1 - draw) * (1 - home_share)])


def synthetic_table(seed: int = 7) -> pd.DataFrame:
    """A study-shaped table: facts, every odds family, de-vigged
    probabilities, pre-match Elo, and all six model outputs."""
    rng = np.random.default_rng(seed)
    rows: list[dict[str, object]] = []
    for league_index, league in enumerate(LEAGUES):
        teams = [f"{league} Team {i}" for i in range(TEAMS_PER_LEAGUE)]
        strength = dict(zip(teams, rng.normal(0.0, 0.5, len(teams)), strict=True))
        for season in SEASONS:
            start = pd.Timestamp(f"{season}-08-10") + pd.Timedelta(days=league_index)
            for round_index, pairs in enumerate(_round_robin(teams)):
                date = start + pd.Timedelta(weeks=round_index)
                for home, away in pairs:
                    fair = _fair(strength[home], strength[away])
                    hg, ag = (int(x) for x in rng.poisson([1.5, 1.1]))
                    row: dict[str, object] = {
                        "league": league,
                        "tier": 1,
                        "season": season,
                        "date": date,
                        "home": home,
                        "away": away,
                        "hg": hg,
                        "ag": ag,
                        "hs": float(rng.integers(5, 20)),
                        "as_": float(rng.integers(3, 16)),
                        "hst": float(rng.integers(1, 8)),
                        "ast": float(rng.integers(1, 6)),
                        "result": "H" if hg > ag else "D" if hg == ag else "A",
                        "over": int(hg + ag > 2),
                    }
                    close = np.clip(fair + rng.normal(0, 0.015, 3), 0.03, None)
                    close = close / close.sum()
                    for j, o in enumerate(football_data.OUTCOMES):
                        pinnacle_open = round(1.0 / (fair[j] * 1.03), 2)
                        row[f"ps_open_{o}"] = pinnacle_open
                        row[f"ps_close_{o}"] = round(1.0 / (close[j] * 1.025), 2)
                        row[f"bfe_open_{o}"] = round(1.0 / (fair[j] * 1.01), 2)
                        row[f"bfe_close_{o}"] = round(1.0 / (close[j] * 1.01), 2)
                        uplift = float(rng.uniform(1.0, 1.08))
                        row[f"best_open_{o}"] = round(pinnacle_open * uplift, 2)
                        row[f"best_open_book_{o}"] = str(rng.choice(BOOKS))
                        row[f"live_best_open_{o}"] = round(pinnacle_open * 1.01, 2)
                        row[f"live_best_open_book_{o}"] = "betfair_ex_uk"
                        row[f"avg_close_{o}"] = round(1.0 / (close[j] * 1.06), 2)
                    for snapshot in ("open", "close"):
                        row[f"ps_{snapshot}_over"] = round(float(rng.uniform(1.75, 2.15)), 2)
                        row[f"ps_{snapshot}_under"] = round(float(rng.uniform(1.75, 2.15)), 2)
                    rows.append(row)
    table = pd.DataFrame(rows).sort_values(["date", "league", "home"], kind="stable")
    table = football_data.add_fair_probabilities(table.reset_index(drop=True))
    table = pd.concat([table, compute_elo(table)], axis=1)
    fair_open = table[[f"p_open_{o}" for o in football_data.OUTCOMES]].to_numpy()
    for prefix in db.MODEL_PREFIXES.values():
        p = np.clip(fair_open + rng.normal(0, 0.03, fair_open.shape), 0.02, None)
        p = p / p.sum(axis=1, keepdims=True)
        for j, o in enumerate(football_data.OUTCOMES):
            table[f"{prefix}_{o}"] = p[:, j]
    table["dc_lam"] = rng.uniform(1.0, 2.0, len(table))
    table["dc_mu"] = rng.uniform(0.7, 1.6, len(table))
    table["dc_over"] = rng.uniform(0.4, 0.6, len(table))
    return table


def synthetic_bets(table: pd.DataFrame) -> dict[str, pd.DataFrame]:
    return {
        "log_pool": betting.select_bets(table, study.MODEL_COLUMNS["Log-pool ensemble"], STRATEGY),
        "line_shopping": betting.select_bets(
            table, study.MODEL_COLUMNS["Pinnacle opening"], STRATEGY
        ),
    }


@pytest.fixture(scope="module")
def table() -> pd.DataFrame:
    return synthetic_table()


@pytest.fixture(scope="module")
def bets(table: pd.DataFrame) -> dict[str, pd.DataFrame]:
    return synthetic_bets(table)


@pytest.fixture(scope="module")
def tables(table: pd.DataFrame, bets: dict[str, pd.DataFrame]) -> db.AnalyticsTables:
    return db.build_tables(table, bets)


@pytest.fixture
def con(tables: db.AnalyticsTables) -> Iterator[duckdb.DuckDBPyConnection]:
    connection = db.connect(tables)
    yield connection
    connection.close()


def _count(con: duckdb.DuckDBPyConnection, sql: str) -> int:
    row = con.execute(sql).fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# Schema and loading
# ---------------------------------------------------------------------------


def test_synthetic_programme_has_bets_in_every_league_and_season(
    bets: dict[str, pd.DataFrame],
) -> None:
    for frame in bets.values():
        assert set(frame["league"]) == set(LEAGUES)
        assert set(frame["season"]) == set(SEASONS)
        assert len(frame) >= 30


def test_every_table_loads_with_its_keys_intact(
    tables: db.AnalyticsTables, table: pd.DataFrame, con: duckdb.DuckDBPyConnection
) -> None:
    n = len(table)
    assert len(tables.matches) == n
    assert len(tables.pre_match_ratings) == n
    assert len(tables.model_predictions) == n * len(db.MODEL_PREFIXES)
    # 5 sources x 3 selections for 1x2 (Pinnacle and Betfair twice), + 4 O/U.
    assert len(tables.odds_snapshots) == n * (3 * 7 + 4)
    for name, frame in tables.items():
        assert _count(con, f"SELECT COUNT(*) FROM {name}") == len(frame), name
    orphans = _count(
        con,
        "SELECT COUNT(*) FROM backtest_bets b LEFT JOIN matches m USING (match_id) "
        "WHERE m.match_id IS NULL",
    )
    assert orphans == 0


def test_schema_rejects_rows_that_break_its_rules(con: duckdb.DuckDBPyConnection) -> None:
    match_id = con.execute("SELECT match_id FROM matches LIMIT 1").fetchone()
    assert match_id is not None
    with pytest.raises(duckdb.ConstraintException):
        con.execute(
            "INSERT INTO odds_snapshots "
            "VALUES (?, 'pinnacle', 'open', '1x2', 'H', 0.9, NULL, NULL)",
            [match_id[0]],
        )
    with pytest.raises(duckdb.ConstraintException):
        con.execute(
            "INSERT INTO model_predictions VALUES ('no-such-match', 'elo', 0.4, 0.3, 0.3, NULL)"
        )


def test_under_probability_is_the_complement_of_over(tables: db.AnalyticsTables) -> None:
    ou = tables.odds_snapshots[tables.odds_snapshots["market"] == "ou_2_5"]
    pivot = ou.pivot_table(
        index=["match_id", "snapshot"], columns="selection", values="fair_probability"
    )
    assert np.allclose(pivot["over"] + pivot["under"], 1.0)


def test_unbettable_prices_are_dropped(table: pd.DataFrame) -> None:
    broken = table.copy()
    broken.loc[0, "best_open_H"] = 1.0
    broken.loc[1, "ps_close_A"] = np.nan
    odds = db.build_tables(broken).odds_snapshots
    assert len(odds) == len(db.build_tables(table).odds_snapshots) - 2
    assert (odds["price"] > 1.0).all()


def test_a_file_database_is_rebuilt_not_appended(
    tables: db.AnalyticsTables, tmp_path: Path
) -> None:
    path = tmp_path / "analytics.duckdb"
    db.connect(tables, path).close()
    con = db.connect(tables, path)
    try:
        assert _count(con, "SELECT COUNT(*) FROM matches") == len(tables.matches)
    finally:
        con.close()


def test_raw_matches_without_model_columns_still_load(table: pd.DataFrame) -> None:
    raw_columns = [
        c for c in table.columns if not c.startswith(("elo", "dc_", "gbm", "ens", "lp_", "cx_"))
    ]
    raw = db.build_tables(table[raw_columns])
    assert raw.model_predictions.empty
    assert raw.pre_match_ratings.empty
    con = db.connect(raw)
    try:
        form = db.run_query(con, "team_form")
    finally:
        con.close()
    assert len(form) == 2 * len(table)
    assert form["elo_pre"].isna().all()


def test_unknown_query_names_are_rejected(con: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(DomainError, match="unknown query"):
        db.run_query(con, "drop_everything")


# ---------------------------------------------------------------------------
# Point-in-time rolling form
# ---------------------------------------------------------------------------


def test_rolling_form_matches_the_pandas_reference(
    tables: db.AnalyticsTables, con: duckdb.DuckDBPyConnection
) -> None:
    form = db.run_query(con, "team_form").set_index(["match_id", "side"]).sort_index()
    reference = db.rolling_form_reference(tables.matches)
    assert form.index.equals(reference.index)
    for column in reference.columns:
        np.testing.assert_allclose(form[column], reference[column], atol=1e-12, err_msg=column)


def test_elo_deltas_and_rest_days_use_only_earlier_matches(
    con: duckdb.DuckDBPyConnection,
) -> None:
    form = db.run_query(con, "team_form").sort_values(["team", "match_date", "match_id"])
    by_team = form.groupby("team")
    np.testing.assert_allclose(
        form["elo_delta_last5"], form["elo_pre"] - by_team["elo_pre"].shift(5), atol=1e-12
    )
    rest = (
        pd.to_datetime(form["match_date"]) - by_team["match_date"].shift(1).pipe(pd.to_datetime)
    ).dt.days
    np.testing.assert_allclose(form["rest_days"], rest)
    first = by_team.head(1)
    assert (first["matches_last5"] == 0).all()
    assert first[["ppg_last5", "goals_for_last10", "rest_days"]].isna().all().all()
    assert form["matches_last10"].max() == 10


def test_rolling_form_never_sees_the_future(table: pd.DataFrame) -> None:
    """Rewrite every result dated on or after a cutoff. Form for matches up
    to and including the cutoff date must not move; later form must."""
    dates = sorted(pd.to_datetime(table["date"]).unique())
    cutoff = dates[len(dates) // 2]
    altered = table.copy()
    after = pd.to_datetime(altered["date"]) >= cutoff
    altered.loc[after, "hg"] = (altered.loc[after, "hg"] + 3) % 5
    altered.loc[after, "ag"] = (altered.loc[after, "ag"] + 1) % 4

    def form_of(frame: pd.DataFrame) -> pd.DataFrame:
        con = db.connect(db.build_tables(frame))
        try:
            out = db.run_query(con, "team_form")
        finally:
            con.close()
        return out.set_index(["match_id", "side"]).sort_index()

    original, rewritten = form_of(table), form_of(altered)
    columns = ["points_last5", "ppg_last10", "goals_for_last5", "goals_against_last10"]
    known = pd.to_datetime(original["match_date"]) <= cutoff
    pd.testing.assert_frame_equal(original.loc[known, columns], rewritten.loc[known, columns])
    assert not original.loc[~known, columns].equals(rewritten.loc[~known, columns])


def test_a_team_playing_twice_on_one_date_is_refused(table: pd.DataFrame) -> None:
    clash = table.iloc[[0]].copy()
    clash["away"] = table.iloc[1]["home"]
    clash["home"] = table.iloc[0]["home"]
    clash["date"] = table.iloc[0]["date"]
    clash["hg"] = 0
    with pytest.raises(DomainError, match="more than one match on"):
        db.build_tables(pd.concat([table, clash.assign(away="E0 Visitor")], ignore_index=True))


# ---------------------------------------------------------------------------
# Kelly stakes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("strategy", ["log_pool", "line_shopping"])
def test_recomputed_kelly_stakes_reproduce_kelly_path(
    bets: dict[str, pd.DataFrame], strategy: str
) -> None:
    frame = bets[strategy]
    stakes = db.kelly_stakes(frame)
    path = betting.kelly_path(frame)

    daily = (
        pd.concat([frame[["date"]], stakes], axis=1)
        .groupby("date", sort=True)
        .agg(
            morning=("bankroll_before", "first"),
            spread=("bankroll_before", "std"),
            pnl=("kelly_pnl", "sum"),
        )
    )
    np.testing.assert_allclose(daily["morning"] + daily["pnl"], path["bankroll"], rtol=0, atol=1e-9)
    # Every bet on a day is sized off that morning's bankroll ...
    assert (daily["spread"].fillna(0.0) == 0.0).all()
    # ... and each morning is the previous evening.
    np.testing.assert_allclose(daily["morning"].iloc[1:], path["bankroll"].iloc[:-1], atol=1e-9)
    assert daily["morning"].iloc[0] == float(db.START_BANKROLL)
    # The 2% cap is never exceeded; with the noisier model's bigger edges it
    # binds on some bets and not on others, so both branches are exercised.
    fraction = stakes["kelly_stake"] / stakes["bankroll_before"]
    assert (fraction >= 0).all()
    assert (fraction <= db.MAX_STAKE_FRACTION + 1e-12).all()
    assert (fraction < db.MAX_STAKE_FRACTION - 1e-6).any()
    if strategy == "log_pool":
        assert (fraction > db.MAX_STAKE_FRACTION - 1e-12).any()


def test_kelly_parameters_flow_through(bets: dict[str, pd.DataFrame]) -> None:
    frame = bets["log_pool"]
    start = Decimal("250")
    stakes = db.kelly_stakes(frame, start=start, fraction=0.5, max_stake_fraction=0.05)
    path = betting.kelly_path(frame, start=start, fraction=0.5, max_stake_fraction=0.05)
    assert float(start) + stakes["kelly_pnl"].sum() == pytest.approx(path["bankroll"].iloc[-1])


def test_sql_daily_bankroll_matches_kelly_path(
    bets: dict[str, pd.DataFrame], con: duckdb.DuckDBPyConnection
) -> None:
    sql = (
        "SELECT bet_date, MAX(bankroll_before) + SUM(kelly_pnl) AS bankroll "
        "FROM backtest_bets WHERE strategy = 'log_pool' GROUP BY bet_date ORDER BY bet_date"
    )
    daily = con.execute(sql).df()
    np.testing.assert_allclose(
        daily["bankroll"], betting.kelly_path(bets["log_pool"])["bankroll"], atol=1e-9
    )


# ---------------------------------------------------------------------------
# Market spreads, CLV and the strategy scorecard
# ---------------------------------------------------------------------------


def test_spreads_reproduce_select_bets_ev_and_clv(
    bets: dict[str, pd.DataFrame], con: duckdb.DuckDBPyConnection
) -> None:
    spreads = db.run_query(con, "market_spreads_clv")
    placed = bets["log_pool"].assign(match_id=db.match_ids(bets["log_pool"]))
    joined = placed.merge(
        spreads[spreads["model"] == "log_pool"],
        on=["match_id", "selection"],
        suffixes=("", "_sql"),
        validate="one_to_one",
    )
    assert len(joined) == len(placed)
    np.testing.assert_allclose(joined["best_price"], joined["price"])
    np.testing.assert_allclose(joined["best_ev"], joined["ev"], atol=1e-12)
    np.testing.assert_allclose(joined["clv_sql"], joined["clv"], atol=1e-12)
    np.testing.assert_allclose(
        joined["spread_close"], joined["p_model"] - joined["p_close"], atol=1e-12
    )


def test_market_overround_and_line_moves(
    tables: db.AnalyticsTables, con: duckdb.DuckDBPyConnection
) -> None:
    spreads = db.run_query(con, "market_spreads_clv")
    assert set(spreads["season_split"]) == {"validation_2016_19", "test_2019_25"}
    assert (spreads["pinnacle_open_overround"] > 1.0).all()
    np.testing.assert_allclose(
        spreads["line_move"], spreads["p_close_fair"] - spreads["p_open_fair"], atol=1e-15
    )
    per_match = spreads.groupby(["match_id", "model"])["p_open_fair"].sum()
    np.testing.assert_allclose(per_match, 1.0, atol=1e-9)


def test_scorecard_buckets_add_up_to_overall(con: duckdb.DuckDBPyConnection) -> None:
    card = db.run_query(con, "strategy_performance")
    assert set(card["dimension"]) == {"overall", "league", "season", "stake_bucket"}
    totals = card.groupby(["strategy", "dimension"])[["n_bets", "flat_profit", "kelly_pnl"]].sum()
    for strategy in card["strategy"].unique():
        overall = totals.loc[(strategy, "overall")]
        for dimension in ("league", "season", "stake_bucket"):
            np.testing.assert_allclose(totals.loc[(strategy, dimension)], overall, atol=1e-9)
    assert card.loc[card["dimension"] != "overall", "kelly_max_drawdown"].isna().all()


def test_flat_drawdown_matches_a_numpy_reference(
    bets: dict[str, pd.DataFrame], con: duckdb.DuckDBPyConnection
) -> None:
    card = db.run_query(con, "strategy_performance").set_index(["strategy", "dimension", "bucket"])
    frame = bets["log_pool"]  # already in (date, match) order, as bet_id is assigned
    for league in LEAGUES:
        profit = frame.loc[frame["league"] == league, "profit"].to_numpy()
        cumulative = np.cumsum(profit)
        peak = np.maximum.accumulate(np.maximum(cumulative, 0.0))
        expected = float(np.max(peak - cumulative))
        got = card.loc[("log_pool", "league", league), "max_drawdown_units"]
        assert got == pytest.approx(expected, abs=1e-9)


def test_validate_agrees_with_summarize_and_path_metrics(
    tables: db.AnalyticsTables, bets: dict[str, pd.DataFrame], con: duckdb.DuckDBPyConnection
) -> None:
    checks = db.validate(con, tables, bets)
    assert len(checks) == 2 + 2 * len(bets)
    failed = [(c.name, c.max_abs_error) for c in checks if not c.passed]
    assert not failed


def test_validate_catches_a_wrong_query(
    tables: db.AnalyticsTables, bets: dict[str, pd.DataFrame], tmp_path: Path
) -> None:
    for name in (db.SCHEMA_FILE, *db.QUERY_FILES.values()):
        (tmp_path / name).write_text((db.SQL_DIR / name).read_text())
    form = tmp_path / db.QUERY_FILES["team_form"]
    # The classic leak: let the window include the current match.
    form.write_text(form.read_text().replace("AND 1 PRECEDING", "AND CURRENT ROW"))
    con = db.connect(tables, sql_dir=tmp_path)
    try:
        checks = db.validate(con, tables, bets, sql_dir=tmp_path)
    finally:
        con.close()
    assert not checks[0].passed
    assert all(c.passed for c in checks[1:])


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _study_result(table: pd.DataFrame) -> study.StudyResult:
    return study.StudyResult(
        table=table,
        xi=0.003,
        xi_scores={0.003: 0.96},
        ensemble_weights=pd.DataFrame(),
        strategy=STRATEGY,
        strategy_grid=pd.DataFrame(),
        market_strategy=STRATEGY,
        market_strategy_grid=pd.DataFrame(),
    )


def test_cli_runs_from_a_cached_study(
    table: pd.DataFrame, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cache = tmp_path / "study.pkl"
    cache.write_bytes(pickle.dumps(_study_result(table)))
    out = tmp_path / "analytics"
    database = tmp_path / "analytics.duckdb"
    code = cli.main(["--cache", str(cache), "--db", str(database), "--out", str(out)])
    printed = capsys.readouterr().out
    assert code == 0, printed
    assert "FAIL" not in printed
    assert database.exists()
    for name in db.QUERY_FILES:
        assert len(pd.read_csv(out / f"{name}.csv")) > 0
    # Only the test seasons are bet on, as in reports/RESULTS.md.
    con = duckdb.connect(str(database), read_only=True)
    try:
        seasons = con.execute(
            "SELECT DISTINCT m.season FROM backtest_bets JOIN matches m USING (match_id) ORDER BY 1"
        ).fetchall()
    finally:
        con.close()
    assert [s for (s,) in seasons] == [s for s in SEASONS if s in study.TEST_SEASONS]


def test_cli_runs_the_study_when_no_cache_exists(
    table: pd.DataFrame, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []

    def fake_run(data_dir: Path, *, download: bool) -> study.StudyResult:
        calls.append(data_dir)
        assert download is False
        return _study_result(table)

    monkeypatch.setattr(study, "run", fake_run)
    cache = tmp_path / "nested" / "study.pkl"
    assert cli.main(["--cache", str(cache), "--no-download", "--data-dir", str(tmp_path)]) == 0
    assert calls == [tmp_path]
    assert cache.exists()

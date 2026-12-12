"""DuckDB analytics layer over the walk-forward study's data.

The study (`soccer_quant.research`) works on one wide pandas DataFrame per
run: one row per match with every price, rating and model output as a
column. This module projects that frame, plus the bets
`research.betting.select_bets` places, into the six normalised tables of
`sql/00_schema.sql`, loads them into DuckDB, runs the analytical queries in
`sql/`, and checks the SQL results against the study's own pandas/NumPy code.

DuckDB rather than SQLite or Postgres (ADR-0005): it is already the
platform's in-process analytical engine, reads pandas frames directly, needs
no server, and has the window-function and `FILTER` support the queries use.

Read-only by design. Nothing here writes back into the study, and the
modelling and staking code it reads from (`research.betting`,
`risk.staking`, the LightGBM and PyMC models) is called, never changed.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from decimal import Decimal
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.research import betting, football_data
from soccer_quant.risk.staking import FractionalKelly

SQL_DIR = Path(__file__).resolve().parents[3] / "sql"
"""The repository's `sql/` directory: `src/soccer_quant/analytics/db.py` -> repo root."""

SCHEMA_FILE = "00_schema.sql"
QUERY_FILES: dict[str, str] = {
    "team_form": "10_team_form.sql",
    "market_spreads_clv": "20_market_spreads_clv.sql",
    "strategy_performance": "30_strategy_performance.sql",
}

OUTCOMES = football_data.OUTCOMES

START_BANKROLL = Decimal("1000")
KELLY_FRACTION = 0.25
MAX_STAKE_FRACTION = 0.02
"""Defaults identical to `research.betting.kelly_path`'s, so stakes reconcile."""

MODEL_PREFIXES: dict[str, str] = {
    "elo": "elo",
    "dixon_coles": "dc",
    "lightgbm": "gbm",
    "linear_stacking": "ens",
    "log_pool": "lp",
    "closing_challenge": "cx",
}
"""`model_predictions.model` -> the study table's `<prefix>_H/D/A` columns."""


@dataclass(frozen=True, slots=True)
class _OddsColumn:
    source: str
    snapshot: str
    market: str
    selection: str
    price: str
    book: str | None = None
    fair: str | None = None


def _odds_columns() -> tuple[_OddsColumn, ...]:
    specs: list[_OddsColumn] = []
    for o in OUTCOMES:
        for snapshot in ("open", "close"):
            specs.append(
                _OddsColumn(
                    "pinnacle", snapshot, "1x2", o, f"ps_{snapshot}_{o}", None, f"p_{snapshot}_{o}"
                )
            )
            specs.append(
                _OddsColumn(
                    "betfair_exchange",
                    snapshot,
                    "1x2",
                    o,
                    f"bfe_{snapshot}_{o}",
                    None,
                    f"p_bfe_{snapshot}_{o}",
                )
            )
        specs.append(
            _OddsColumn("best_of_six", "open", "1x2", o, f"best_open_{o}", f"best_open_book_{o}")
        )
        specs.append(
            _OddsColumn(
                "best_live", "open", "1x2", o, f"live_best_open_{o}", f"live_best_open_book_{o}"
            )
        )
        specs.append(_OddsColumn("market_average", "close", "1x2", o, f"avg_close_{o}"))
    for snapshot in ("open", "close"):
        specs.append(
            _OddsColumn(
                "pinnacle",
                snapshot,
                "ou_2_5",
                "over",
                f"ps_{snapshot}_over",
                None,
                f"p_{snapshot}_over",
            )
        )
        # The study stores only P(over); P(under) is its complement.
        specs.append(
            _OddsColumn(
                "pinnacle",
                snapshot,
                "ou_2_5",
                "under",
                f"ps_{snapshot}_under",
                None,
                f"p_{snapshot}_over",
            )
        )
    return tuple(specs)


ODDS_COLUMNS = _odds_columns()


@dataclass(frozen=True, slots=True)
class AnalyticsTables:
    """The six tables of `sql/00_schema.sql`, as DataFrames, in load order
    (every table's foreign keys point at a table earlier in the list)."""

    leagues: pd.DataFrame
    matches: pd.DataFrame
    odds_snapshots: pd.DataFrame
    pre_match_ratings: pd.DataFrame
    model_predictions: pd.DataFrame
    backtest_bets: pd.DataFrame

    def items(self) -> list[tuple[str, pd.DataFrame]]:
        return [(f.name, getattr(self, f.name)) for f in fields(self)]


# ---------------------------------------------------------------------------
# Projection: study DataFrame -> normalised tables
# ---------------------------------------------------------------------------


def match_ids(frame: pd.DataFrame) -> pd.Series:
    """`derive_canonical_id(FIXTURE, league, season, date, home, away)` for
    every row of a frame carrying those columns (the study table or a bets
    frame). Deterministic, so a bet maps to its match without a join key."""
    dates = pd.to_datetime(frame["date"])
    ids = [
        derive_canonical_id(EntityType.FIXTURE, str(league), int(season), d.date(), str(h), str(a))
        for league, season, d, h, a in zip(
            frame["league"], frame["season"], dates, frame["home"], frame["away"], strict=True
        )
    ]
    return pd.Series(ids, index=frame.index, dtype="object")


def _require_columns(frame: pd.DataFrame, columns: Sequence[str], what: str) -> None:
    missing = [c for c in columns if c not in frame.columns]
    if missing:
        raise DomainError(f"{what} is missing columns: {missing}")


def _leagues() -> pd.DataFrame:
    return pd.DataFrame(
        [(lg.code, lg.name, lg.country, lg.tier) for lg in football_data.LEAGUES],
        columns=["league_code", "name", "country", "tier"],
    )


def _matches(table: pd.DataFrame, ids: pd.Series) -> pd.DataFrame:
    _require_columns(
        table, ["league", "season", "date", "home", "away", "hg", "ag"], "the study table"
    )
    hg = table["hg"].astype("int64")
    ag = table["ag"].astype("int64")
    result = np.select([hg > ag, hg == ag], ["H", "D"], "A")
    out = pd.DataFrame(
        {
            "match_id": ids,
            "league_code": table["league"].astype(str),
            "season": table["season"].astype("int64"),
            "match_date": pd.to_datetime(table["date"]).dt.date,
            "home_team": table["home"].astype(str),
            "away_team": table["away"].astype(str),
            "home_goals": hg,
            "away_goals": ag,
            "home_shots": _optional(table, "hs"),
            "away_shots": _optional(table, "as_"),
            "home_shots_on_target": _optional(table, "hst"),
            "away_shots_on_target": _optional(table, "ast"),
            "result": result,
            "over_2_5": (hg + ag) > 2,
        }
    )
    _check_one_match_per_team_per_date(out)
    if out["match_id"].duplicated().any():
        raise DomainError("the study table contains the same match twice")
    return out.reset_index(drop=True)


def _optional(table: pd.DataFrame, column: str) -> pd.Series:
    if column not in table.columns:
        return pd.Series(np.nan, index=table.index, dtype="float64")
    return pd.to_numeric(table[column], errors="coerce").astype("float64")


def _check_one_match_per_team_per_date(matches: pd.DataFrame) -> None:
    """The rolling-form windows in `sql/10_team_form.sql` order a team's
    matches by date; a team listed twice on one date would make "earlier
    match" ambiguous, so it is rejected here rather than silently ordered."""
    sides = pd.concat(
        [
            matches[["home_team", "match_date"]].set_axis(["team", "match_date"], axis=1),
            matches[["away_team", "match_date"]].set_axis(["team", "match_date"], axis=1),
        ]
    )
    clashes = sides[sides.duplicated(keep=False)]
    if not clashes.empty:
        first = clashes.iloc[0]
        raise DomainError(
            f"{first['team']} has more than one match on {first['match_date']}; "
            "point-in-time form needs one match per team per date"
        )


def _odds_snapshots(table: pd.DataFrame, ids: pd.Series) -> pd.DataFrame:
    frames = []
    for spec in ODDS_COLUMNS:
        if spec.price not in table.columns:
            continue
        price = pd.to_numeric(table[spec.price], errors="coerce")
        if spec.fair is not None and spec.fair in table.columns:
            fair = pd.to_numeric(table[spec.fair], errors="coerce")
            if spec.selection == "under":
                fair = 1.0 - fair
        else:
            fair = pd.Series(np.nan, index=table.index)
        book = (
            table[spec.book].astype("object")
            if spec.book is not None and spec.book in table.columns
            else pd.Series(None, index=table.index, dtype="object")
        )
        frame = pd.DataFrame(
            {
                "match_id": ids,
                "source": spec.source,
                "snapshot": spec.snapshot,
                "market": spec.market,
                "selection": spec.selection,
                "price": price.astype("float64"),
                "book": book.where(book.notna(), None),
                "fair_probability": fair.astype("float64"),
            }
        )
        # A price of 1.0 or less is not a bettable quote (and violates the
        # schema's CHECK); football-data.co.uk has a handful of such typos.
        frames.append(frame[frame["price"].notna() & (frame["price"] > 1.0)])
    columns = ["match_id", "source", "snapshot", "market", "selection", "price", "book"]
    if not frames:
        return pd.DataFrame(columns=[*columns, "fair_probability"])
    return pd.concat(frames, ignore_index=True)


def _pre_match_ratings(table: pd.DataFrame, ids: pd.Series) -> pd.DataFrame:
    sources = {
        "elo_home": "elo_home",
        "elo_away": "elo_away",
        "elo_diff": "elo_diff",
        "dc_lambda": "dc_lam",
        "dc_mu": "dc_mu",
    }
    out = pd.DataFrame({"match_id": ids})
    for target, source in sources.items():
        out[target] = _optional(table, source)
    has_any = out[list(sources)].notna().any(axis=1)
    return out[has_any].reset_index(drop=True)


def _model_predictions(table: pd.DataFrame, ids: pd.Series) -> pd.DataFrame:
    frames = []
    for model, prefix in MODEL_PREFIXES.items():
        cols = [f"{prefix}_{o}" for o in OUTCOMES]
        if not all(c in table.columns for c in cols):
            continue
        frame = pd.DataFrame(
            {
                "match_id": ids,
                "model": model,
                "p_home": table[cols[0]].astype("float64"),
                "p_draw": table[cols[1]].astype("float64"),
                "p_away": table[cols[2]].astype("float64"),
                "p_over": _optional(table, f"{prefix}_over"),
            }
        )
        frames.append(frame[frame[["p_home", "p_draw", "p_away"]].notna().all(axis=1)])
    if not frames:
        return pd.DataFrame(columns=["match_id", "model", "p_home", "p_draw", "p_away", "p_over"])
    return pd.concat(frames, ignore_index=True)


def kelly_stakes(
    bets: pd.DataFrame,
    *,
    start: Decimal = START_BANKROLL,
    fraction: float = KELLY_FRACTION,
    max_stake_fraction: float = MAX_STAKE_FRACTION,
) -> pd.DataFrame:
    """The stake `research.betting.kelly_path` puts on each individual bet.

    `kelly_path` returns only one bankroll per day. This replays the same
    loop -- the same `FractionalKelly` policy, the same `ExpectedValue`
    construction, the same 2% cap and the same "every bet on a day is sized
    off that morning's bankroll" rule, all in `Decimal` -- and keeps each
    bet's stake. The unit tests pin the result to `kelly_path`'s bankroll
    path, so the two cannot drift apart unnoticed.

    Returns `kelly_stake`, `bankroll_before` and `kelly_pnl`, indexed like `bets`.
    """
    policy = FractionalKelly(fraction=fraction)
    cap = Decimal(str(max_stake_fraction))
    stake = pd.Series(np.nan, index=bets.index, dtype="float64")
    before = pd.Series(np.nan, index=bets.index, dtype="float64")
    pnl_out = pd.Series(np.nan, index=bets.index, dtype="float64")
    bankroll = start
    for _, day in bets.groupby("date", sort=True):
        morning = bankroll
        day_pnl = Decimal("0")
        rows = day[["price", "p_model", "won"]].itertuples(index=False)
        for idx, (price, p_model, won) in zip(day.index, rows, strict=True):
            evaluation = ExpectedValue(
                model_probability=float(p_model),
                market_probability=1.0 / float(price),
                price=Decimal(str(round(float(price), 4))),
                expected_value=float(p_model) * float(price) - 1.0,
                edge=float(p_model) - 1.0 / float(price),
            )
            amount = min(policy.propose_stake(evaluation, bankroll=morning), morning * cap)
            bet_pnl = amount * (evaluation.price - 1) if won else -amount
            day_pnl += bet_pnl
            stake[idx] = float(amount)
            before[idx] = float(morning)
            pnl_out[idx] = float(bet_pnl)
        bankroll = morning + day_pnl
    return pd.DataFrame({"kelly_stake": stake, "bankroll_before": before, "kelly_pnl": pnl_out})


_BET_COLUMNS = ["date", "league", "season", "home", "away", "selection", "price", "p_model", "won"]


def _backtest_bets(
    bets: Mapping[str, pd.DataFrame],
    *,
    start: Decimal,
    fraction: float,
    max_stake_fraction: float,
) -> pd.DataFrame:
    frames = []
    for strategy, frame in bets.items():
        if frame.empty:
            continue
        _require_columns(frame, _BET_COLUMNS, f"bets for strategy {strategy!r}")
        kelly = kelly_stakes(
            frame, start=start, fraction=fraction, max_stake_fraction=max_stake_fraction
        )
        price = frame["price"].astype("float64")
        p_model = frame["p_model"].astype("float64")
        out = pd.DataFrame(
            {
                "strategy": strategy,
                "match_id": match_ids(frame),
                "bet_date": pd.to_datetime(frame["date"]).dt.date,
                "selection": frame["selection"].astype(str),
                "book": frame["book"].astype("object") if "book" in frame else None,
                "price": price,
                "p_model": p_model,
                "p_close": _optional(frame, "p_close"),
                "ev": _optional(frame, "ev").fillna(p_model * price - 1.0),
                "won": frame["won"].astype(bool),
                "flat_profit": np.where(frame["won"].astype(bool), price - 1.0, -1.0),
                "clv": _optional(frame, "clv"),
                **{c: kelly[c] for c in kelly.columns},
            }
        )
        frames.append(out)
    columns = [
        "bet_id", "strategy", "match_id", "bet_date", "selection", "book", "price", "p_model",
        "p_close", "ev", "won", "flat_profit", "clv", "kelly_stake", "bankroll_before", "kelly_pnl",
    ]  # fmt: skip
    if not frames:
        return pd.DataFrame(columns=columns)
    out = pd.concat(frames, ignore_index=True)
    out.insert(0, "bet_id", np.arange(1, len(out) + 1, dtype="int64"))
    return out[columns]


def build_tables(
    table: pd.DataFrame,
    bets: Mapping[str, pd.DataFrame] | None = None,
    *,
    start: Decimal = START_BANKROLL,
    fraction: float = KELLY_FRACTION,
    max_stake_fraction: float = MAX_STAKE_FRACTION,
) -> AnalyticsTables:
    """Project a study table (`StudyResult.table`, or just
    `football_data.load_matches` output) and named bet frames
    (`betting.select_bets` output) onto the six analytics tables.

    Columns the input lacks simply produce no rows: `load_matches` output on
    its own gives matches, leagues and odds but no ratings or predictions.
    """
    table = table.reset_index(drop=True)
    ids = match_ids(table)
    return AnalyticsTables(
        leagues=_leagues(),
        matches=_matches(table, ids),
        odds_snapshots=_odds_snapshots(table, ids),
        pre_match_ratings=_pre_match_ratings(table, ids),
        model_predictions=_model_predictions(table, ids),
        backtest_bets=_backtest_bets(
            bets or {}, start=start, fraction=fraction, max_stake_fraction=max_stake_fraction
        ),
    )


# ---------------------------------------------------------------------------
# DuckDB: load and query
# ---------------------------------------------------------------------------


def connect(
    tables: AnalyticsTables,
    database: str | Path = ":memory:",
    *,
    sql_dir: Path = SQL_DIR,
) -> duckdb.DuckDBPyConnection:
    """Create the schema in `database` (in memory by default) and load `tables`.

    A file database is rebuilt from scratch: the six tables are dropped and
    recreated, so a reload never mixes two runs' rows.
    """
    con = duckdb.connect(str(database))
    try:
        for name, _ in reversed(tables.items()):
            con.execute(f"DROP TABLE IF EXISTS {name}")
        con.execute((sql_dir / SCHEMA_FILE).read_text())
        for name, frame in tables.items():
            if frame.empty:
                continue
            con.register("_incoming", frame)
            con.execute(f"INSERT INTO {name} BY NAME SELECT * FROM _incoming")
            con.unregister("_incoming")
    except BaseException:
        con.close()
        raise
    return con


def query_sql(name: str, *, sql_dir: Path = SQL_DIR) -> str:
    """The text of one of the analytical queries in `QUERY_FILES`."""
    if name not in QUERY_FILES:
        raise DomainError(f"unknown query {name!r}; expected one of {sorted(QUERY_FILES)}")
    return (sql_dir / QUERY_FILES[name]).read_text()


def run_query(
    con: duckdb.DuckDBPyConnection, name: str, *, sql_dir: Path = SQL_DIR
) -> pd.DataFrame:
    """Run one analytical query (`team_form`, `market_spreads_clv`,
    `strategy_performance`) and return its result as a DataFrame."""
    frame: pd.DataFrame = con.execute(query_sql(name, sql_dir=sql_dir)).df()
    return frame


# ---------------------------------------------------------------------------
# Validation: SQL vs the study's pandas/NumPy code
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Check:
    """One comparison between a SQL result and its pandas/NumPy reference."""

    name: str
    max_abs_error: float
    tolerance: float
    detail: str = ""

    @property
    def passed(self) -> bool:
        return math.isfinite(self.max_abs_error) and self.max_abs_error <= self.tolerance


def rolling_form_reference(matches: pd.DataFrame) -> pd.DataFrame:
    """`sql/10_team_form.sql`'s point-in-time windows, written in pandas:
    group by team, sort by date, `shift(1)` so a match never sees itself,
    then roll. Indexed by (match_id, side)."""
    home = pd.DataFrame(
        {
            "match_id": matches["match_id"],
            "match_date": pd.to_datetime(matches["match_date"]),
            "team": matches["home_team"],
            "side": "home",
            "gf": matches["home_goals"].astype(float),
            "ga": matches["away_goals"].astype(float),
        }
    )
    away = pd.DataFrame(
        {
            "match_id": matches["match_id"],
            "match_date": pd.to_datetime(matches["match_date"]),
            "team": matches["away_team"],
            "side": "away",
            "gf": matches["away_goals"].astype(float),
            "ga": matches["home_goals"].astype(float),
        }
    )
    sides = pd.concat([home, away], ignore_index=True)
    sides["pts"] = np.select(
        [sides["gf"] > sides["ga"], sides["gf"] == sides["ga"]], [3.0, 1.0], 0.0
    )
    sides = sides.sort_values(["team", "match_date", "match_id"], kind="stable")
    grouped = sides.groupby("team", sort=False)
    out = sides[["match_id", "side"]].copy()
    for window in (5, 10):
        for column, name in (("pts", "ppg"), ("gf", "goals_for"), ("ga", "goals_against")):
            prior = grouped[column].shift(1)
            out[f"{name}_last{window}"] = (
                prior.groupby(sides["team"]).rolling(window, min_periods=1).mean().droplevel(0)
            )
        out[f"points_last{window}"] = (
            grouped["pts"].shift(1).groupby(sides["team"]).rolling(window, min_periods=1).sum()
        ).droplevel(0)
    return out.set_index(["match_id", "side"]).sort_index()


def _max_abs(a: pd.Series | np.ndarray, b: pd.Series | np.ndarray) -> float:
    left = np.asarray(a, dtype=float)
    right = np.asarray(b, dtype=float)
    if left.shape != right.shape:
        return math.inf
    both_nan = np.isnan(left) & np.isnan(right)
    diff = np.abs(left - right)
    diff[both_nan] = 0.0
    return float(np.max(diff)) if diff.size else 0.0


def validate(
    con: duckdb.DuckDBPyConnection,
    tables: AnalyticsTables,
    bets: Mapping[str, pd.DataFrame] | None = None,
    *,
    start: Decimal = START_BANKROLL,
    sql_dir: Path = SQL_DIR,
) -> list[Check]:
    """Recompute what the SQL computes with the study's own pandas/NumPy
    code and report the largest absolute difference for each comparison."""
    checks: list[Check] = []

    # 1. Rolling form against a pandas groupby/shift/rolling reference.
    form = run_query(con, "team_form", sql_dir=sql_dir)
    form = form.set_index(["match_id", "side"]).sort_index()
    reference = rolling_form_reference(tables.matches)
    columns = [c for c in reference.columns if c in form.columns]
    worst = max((_max_abs(form[c], reference.loc[form.index, c]) for c in columns), default=0.0)
    checks.append(Check("rolling form vs pandas", worst, 1e-9, f"{len(form):,} team-match rows"))

    # 2. Pinnacle overround against football_data.overround.
    spreads = run_query(con, "market_spreads_clv", sql_dir=sql_dir)
    pin = tables.odds_snapshots[
        (tables.odds_snapshots["source"] == "pinnacle")
        & (tables.odds_snapshots["market"] == "1x2")
        & (tables.odds_snapshots["snapshot"] == "open")
    ]
    books = pin.groupby("match_id")["price"].agg(list)
    books = books[books.map(len) == len(OUTCOMES)]
    expected = books.map(football_data.overround)
    got = spreads.drop_duplicates("match_id").set_index("match_id")["pinnacle_open_overround"]
    common = expected.index.intersection(got.index)
    checks.append(
        Check(
            "Pinnacle overround vs football_data.overround",
            _max_abs(got.loc[common], expected.loc[common]),
            1e-12,
            f"{len(common):,} matches",
        )
    )

    # 3. Strategy ROI, win rate and CLV against betting.summarize, and the
    #    Kelly drawdown/final bankroll against betting.kelly_path.
    scorecard = run_query(con, "strategy_performance", sql_dir=sql_dir)
    overall = scorecard[scorecard["dimension"] == "overall"].set_index("strategy")
    for strategy, frame in (bets or {}).items():
        if frame.empty:
            continue
        summary = betting.summarize(frame, n_resamples=10)
        columns = ["n_bets", "flat_roi", "win_rate", "mean_clv", "beat_close_rate"]
        columns += ["kelly_pnl", "kelly_max_drawdown"]
        values = overall.loc[[strategy], columns].to_numpy(dtype=float)[0]
        row = dict(zip(columns, (float(v) for v in values), strict=True))
        checks.append(
            Check(
                f"{strategy}: ROI, win rate, CLV vs betting.summarize",
                max(
                    abs(row["n_bets"] - summary.n_bets),
                    abs(row["flat_roi"] - summary.roi),
                    abs(row["win_rate"] - summary.hit_rate),
                    abs(row["mean_clv"] - summary.mean_clv),
                    abs(row["beat_close_rate"] - summary.clv_beat_rate),
                ),
                1e-9,
                f"{summary.n_bets:,} bets",
            )
        )
        metrics = betting.path_metrics(betting.kelly_path(frame, start=start), float(start))
        final = float(start) + row["kelly_pnl"]
        checks.append(
            Check(
                f"{strategy}: Kelly drawdown and final bankroll vs betting.kelly_path",
                max(
                    abs(row["kelly_max_drawdown"] - metrics["max_drawdown"]),
                    abs(final - metrics["final"]) / metrics["final"],
                ),
                1e-9,
                f"final bankroll {metrics['final']:,.2f}",
            )
        )
    return checks

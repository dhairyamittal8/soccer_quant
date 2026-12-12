"""`python -m soccer_quant.analytics` -- load the study into DuckDB, run the
analytical SQL in `sql/`, and validate it against the study's pandas code.

Reuses the study cache `make report` writes (data/study.pkl), running the
walk-forward study first if it is absent. Bets are the report's own: the
log-pool ensemble and the Pinnacle-opening line-shopping control, on the
test seasons, with each strategy's validation-chosen thresholds.

Exits non-zero if any SQL result disagrees with its pandas reference.
"""

from __future__ import annotations

import argparse
import pickle
import sys
from pathlib import Path

import pandas as pd

from soccer_quant.analytics import db
from soccer_quant.research import betting, study


def report_bets(result: study.StudyResult) -> dict[str, pd.DataFrame]:
    """The two bet sets `research.report.write` analyses, keyed by the
    `backtest_bets.strategy` name they are stored under."""
    test = study.evaluable(result.table, study.TEST_SEASONS)
    return {
        "log_pool": betting.select_bets(
            test, study.MODEL_COLUMNS[study.BETTING_MODEL], result.strategy
        ),
        "line_shopping": betting.select_bets(
            test, study.MODEL_COLUMNS["Pinnacle opening"], result.market_strategy
        ),
    }


def load_study(cache: Path | None, data_dir: Path, *, download: bool) -> study.StudyResult:
    if cache is not None and cache.exists():
        print(f"Loading cached study from {cache}")
        loaded: study.StudyResult = pickle.loads(cache.read_bytes())
        return loaded
    print("Running walk-forward study:")
    result = study.run(data_dir, download=download)
    if cache is not None:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(pickle.dumps(result))
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m soccer_quant.analytics", description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("data/study.pkl"))
    parser.add_argument("--data-dir", type=Path, default=Path("data/football_data"))
    parser.add_argument("--no-download", action="store_true", help="use cached CSVs only")
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="write a DuckDB file here (rebuilt each run) instead of working in memory",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="also write each query's result to <out>/<query>.csv",
    )
    args = parser.parse_args(argv)

    result = load_study(args.cache, args.data_dir, download=not args.no_download)
    bets = report_bets(result)
    tables = db.build_tables(result.table, bets)
    for name, frame in tables.items():
        print(f"  {name:<18} {len(frame):>9,} rows")

    con = db.connect(tables, args.db if args.db is not None else ":memory:")
    try:
        if args.out is not None:
            args.out.mkdir(parents=True, exist_ok=True)
            for name in db.QUERY_FILES:
                path = args.out / f"{name}.csv"
                db.run_query(con, name).to_csv(path, index=False)
                print(f"Wrote {path}")

        scorecard = db.run_query(con, "strategy_performance")
        overall = scorecard[scorecard["dimension"] == "overall"]
        print("\nStrategy scorecard (flat stakes; Kelly as in reports/RESULTS.md):")
        for row in overall.itertuples(index=False):
            print(
                f"  {row.strategy:<14} {row.n_bets:>6,} bets  ROI {row.flat_roi:+.2%}  "
                f"win {row.win_rate:.1%}  CLV {row.mean_clv:+.2%}  "
                f"Kelly max DD {row.kelly_max_drawdown:.1%}"
            )

        checks = db.validate(con, tables, bets)
    finally:
        con.close()

    print("\nSQL vs pandas/NumPy:")
    for check in checks:
        mark = "ok  " if check.passed else "FAIL"
        print(f"  {mark} {check.name}: max |diff| {check.max_abs_error:.2e} ({check.detail})")
    return 0 if all(c.passed for c in checks) else 1


if __name__ == "__main__":
    sys.exit(main())

"""CLI: `python -m soccer_quant.arbforge.backtest`.

    # Real data: football-data.co.uk season CSVs you've downloaded locally
    python -m soccer_quant.arbforge.backtest --csv data/football_data/ --record

    # Offline smoke run on SYNTHETIC data (never recorded, never trusted)
    python -m soccer_quant.arbforge.backtest --synthetic

`--record` appends each strategy's gate result to the SQLite store. The live
scanner trusts +EV flags only once `consensus_ev` has a passing row there.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from soccer_quant.arbforge.backtest import (
    REQUIRED_CHECKS,
    BacktestReport,
    record_gate,
    run_backtest,
    strategy_names,
)
from soccer_quant.arbforge.backtest.replay import SMALL_SEGMENT, BetRecord, StrategyResult
from soccer_quant.arbforge.backtest.ruin import ruin_analysis
from soccer_quant.arbforge.backtest.trials import (
    log_trials,
    prior_trials,
    strategy_code_fingerprint,
)
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.db import connect, utc_now
from soccer_quant.arbforge.models.cache import data_fingerprint
from soccer_quant.arbforge.models.history import load_csvs
from soccer_quant.arbforge.models.synthetic import write_league
from soccer_quant.config.settings import load_settings


def _paths(inputs: Sequence[str]) -> list[Path]:
    out: list[Path] = []
    for raw in inputs:
        p = Path(raw)
        out.extend(sorted(p.glob("*.csv")) if p.is_dir() else [p])
    return out


def _f(value: object, pct: bool = False) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.2%}" if pct else f"{value:.4f}"
    return str(value)


def _segment_lines(
    title: str,
    strategies: Sequence[StrategyResult],
    key: Callable[[BetRecord], str] | None = None,
) -> list[str]:
    """ROI/CLV per segment (league by default) for each strategy, only when
    bets span more than one segment, with the count of losing segments. A
    strategy that wins in one league or season and loses in the rest shows
    it here (CLAUDE.md rule 8: show losing folds)."""
    rows = [(s, s.segments() if key is None else s.segments(key)) for s in strategies if s.bets]
    if not any(len(segs) > 1 for _, segs in rows):
        return []
    lines = ["", f"{title} (* = fewer than {SMALL_SEGMENT} bets: too small to read)"]
    for s, segs in rows:
        cells = []
        for seg in segs:
            mark = "*" if seg.small_sample else ""
            cells.append(
                f"{seg.key}{mark} n={seg.n_bets} roi={_f(seg.roi, True)} "
                f"clv={_f(seg.avg_clv, True)}"
            )
        losing = sum(seg.pnl < 0 for seg in segs)
        lines.append(f"  {s.name:<24} losing {losing}/{len(segs)}: " + " | ".join(cells))
    return lines


def _league_lines(strategies: Sequence[StrategyResult]) -> list[str]:
    return _segment_lines("Per-league", strategies)


def _season_lines(report: BacktestReport) -> list[str]:
    seasons = {r.match.match_id: f"{r.match.season}" for r in report.walk_forward.rows}

    def season(bet: BetRecord) -> str:
        return seasons.get(bet.match_id, "?")

    strategies = [
        *report.strategies.values(),
        report.baseline,
        *report.totals_strategies.values(),
    ]
    return _segment_lines("Per-season (walk-forward test folds)", strategies, season)


def render(
    report: BacktestReport, *, settings: ArbForgeSettings | None = None, ruin_sims: int = 0
) -> str:
    wf = report.walk_forward
    lines = []
    if report.synthetic:
        lines.append("*** SYNTHETIC DATA: results say nothing about real markets ***")
    lines.append(f"test folds={wf.folds} rows={len(wf.rows)} excluded(no price)={wf.excluded_rows}")
    lines.append("")
    lines.append(f"{'model':<26} {'logloss':>8} {'brier':>7} {'rps':>7} {'acc':>6} {'ece':>7}")
    for name, r in report.model_reports.items():
        m = r.pooled
        lines.append(
            f"{name:<26} {m.log_loss:>8.4f} {m.brier:>7.4f} {m.rps:>7.4f} "
            f"{m.accuracy:>6.3f} {m.ece:>7.4f}"
        )
    lines.append("")
    lines.append(
        f"{'strategy':<26} {'bets':>5} {'0-stake':>7} {'staked':>9} {'pnl':>9} {'roi':>8} "
        f"{'roi 90%CI':>19} {'roi@2%slip':>10} {'maxDD':>7} {'avgCLV':>8} {'beat':>6}"
    )
    for s in [*report.strategies.values(), report.baseline]:
        ci = s.roi_interval()
        ci_s = f"[{ci[0]:+.1%},{ci[1]:+.1%}]" if ci else "n/a"
        lines.append(
            f"{s.name:<26} {s.n_bets:>5} {s.flagged_zero_stake:>7} {s.total_staked!s:>9} "
            f"{s.pnl!s:>9} {_f(s.roi, True):>8} {ci_s:>19} "
            f"{_f(s.roi_with_slippage(0.02), True):>10} {_f(s.max_drawdown, True):>7} "
            f"{_f(s.avg_clv, True):>8} {_f(s.clv_beat_rate, True):>6}"
            + ("  RUINED" if s.ruined else "")
            + (f"  halted={s.halted_flags}" if s.halted_flags else "")
        )
    shop = {k: v for k, v in report.line_shopping.items() if v is not None}
    if shop:
        lines.append("")
        lines.append(
            "Line shopping: mean price gain over the median soft book "
            "(edge that needs several books; US live may have fewer)"
        )
        for k, v in shop.items():
            lines.append(f"  {k:<24} {v:+.2%}")
    lines.extend(_league_lines([*report.strategies.values(), report.baseline]))
    lines.extend(_season_lines(report))
    if report.totals_reports:
        lines.append("")
        lines.append("Over/Under 2.5")
        lines.append(f"{'model':<26} {'logloss':>8} {'brier':>7} {'acc':>6} {'ece':>7}")
        for name, r in report.totals_reports.items():
            m = r.pooled
            lines.append(
                f"{name:<26} {m.log_loss:>8.4f} {m.brier:>7.4f} {m.accuracy:>6.3f} {m.ece:>7.4f}"
            )
        baseline_rows = [report.totals_baseline] if report.totals_baseline else []
        for ts in [*report.totals_strategies.values(), *baseline_rows]:
            lines.append(
                f"{ts.name:<26} bets={ts.n_bets:<5} roi={_f(ts.roi, True):>8} "
                f"roi@2%slip={_f(ts.roi_with_slippage(0.02), True):>8} "
                f"maxDD={_f(ts.max_drawdown, True):>7} avgCLV={_f(ts.avg_clv, True):>8}"
                + ("  RUINED" if ts.ruined else "")
                + (f"  halted={ts.halted_flags}" if ts.halted_flags else "")
            )
    if settings is not None and ruin_sims > 0:
        lines.append("")
        lines.append(
            f"Risk of ruin ({ruin_sims} Monte Carlo paths, live sizing; "
            "'market-true' draws outcomes from the Pinnacle close)"
        )
        for st in [*report.strategies.values(), *report.totals_strategies.values()]:
            ra = ruin_analysis(st.bets, settings, simulations=ruin_sims)
            if ra is None:
                continue
            mm = ra.market_true_median
            market_median = "n/a" if mm is None else f"{mm:.2f}"
            lines.append(
                f"{st.name:<26} P(lose half) model-true={ra.model_true_p_halved:>6.1%} "
                f"market-true={_f(ra.market_true_p_halved, True):>6}  ruin "
                f"model={ra.model_true_ruin:.1%} market={_f(ra.market_true_ruin, True)}  "
                f"median bankroll model={ra.model_true_median:.2f} market={market_median}"
            )
    if report.softness:
        lines.append("")
        lines.append("Book softness vs Pinnacle no-vig close (1X2, test folds)")
        for b in report.softness:
            lines.append(
                f"  {b.book:<8} prices={b.prices:<6} +EV share={b.positive_share:>6.1%} "
                f"mean EV at close={b.mean_ev_at_close:>+7.2%}"
            )
    a = report.arbs
    lines.append("")
    lines.append(
        f"historical soft-book 1X2 arbs: {a.arbs}/{a.matches} matches, "
        f"{a.alive_after_rounding} alive after rounding, best margin {_f(a.best_margin, True)}"
    )
    lines.append("")
    lines.append("GATE (all required): " + ", ".join(REQUIRED_CHECKS))
    if report.trials:
        lines.append(
            f"  Bonferroni trials: {report.trials} (this run's strategies plus every distinct "
            "earlier strategy/code version in backtest_trials)"
        )
    for name, g in report.gates.items():
        failed = [c for c in REQUIRED_CHECKS if not g.checks[c]]
        verdict = "PASS" if g.passed else "FAIL"
        extra = f" failed={failed}" if failed else ""
        if report.synthetic:
            extra += " (synthetic data: never trusted)"
        lines.append(f"  {name:<26} {verdict}{extra}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arbforge-backtest", description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv", nargs="+", help="football-data.co.uk CSV files or directories")
    src.add_argument("--synthetic", action="store_true", help="generate synthetic seasons")
    parser.add_argument(
        "--models", default="elo,poisson,dixon_coles,lightgbm,blend_elo,blend_dixon_coles"
    )
    parser.add_argument(
        "--totals-models",
        default="poisson,dixon_coles",
        help="Over/Under 2.5 models (comma-separated; empty string disables totals)",
    )
    parser.add_argument("--min-train-seasons", type=int, default=2)
    parser.add_argument("--min-bets", type=int, default=100)
    parser.add_argument(
        "--no-cache", action="store_true", help="recompute walk-forward predictions"
    )
    parser.add_argument(
        "--ruin-sims", type=int, default=500, help="Monte Carlo paths per strategy (0 to skip)"
    )
    parser.add_argument(
        "--holdout-season",
        type=int,
        help=(
            "development mode: withhold this season (start year) and later, so the "
            "final season is looked at once; can't be combined with --record"
        ),
    )
    parser.add_argument("--record", action="store_true", help="append gate results to the DB")
    parser.add_argument("--json", type=Path, help="also write the full report as JSON")
    args = parser.parse_args(argv)
    if args.synthetic and args.record:
        parser.error("--record is not allowed with --synthetic")
    if args.record and (args.min_bets < 100 or args.min_train_seasons < 2):
        parser.error(
            "--record requires the default gate: --min-bets >= 100, --min-train-seasons >= 2"
        )
    if args.holdout_season is not None and args.record:
        parser.error("--record is not allowed with --holdout-season (gate on all seasons)")
    settings = load_settings().arbforge

    if args.synthetic:
        tmp = Path(tempfile.mkdtemp(prefix="arbforge-synth-"))
        paths = [
            write_league(tmp / "E0.csv", div="E0", seed=1, teams=16),
            write_league(tmp / "SP1.csv", div="SP1", seed=2, teams=16),
        ]
    else:
        paths = _paths(args.csv)
    loaded = load_csvs(paths)
    print(
        f"loaded {len(loaded.matches)} matches from {loaded.files} files "
        f"(skipped rows: {loaded.skipped_rows})",
        file=sys.stderr,
    )
    if loaded.synthetic_rows and loaded.real_rows:
        # A single marked row must not exempt a run on real data from the
        # trial ledger (review 3 #2).
        parser.error(
            f"refusing to mix {loaded.synthetic_rows} synthetic-marked rows with "
            f"{loaded.real_rows} real rows; pass only one kind"
        )
    synthetic = args.synthetic or loaded.synthetic_rows > 0
    if synthetic and not args.synthetic:
        print(
            f"SYNTHETIC: {loaded.synthetic_rows} rows carry the synthetic marker; "
            "treating the run as synthetic (never trusted)",
            file=sys.stderr,
        )
        if args.record:
            parser.error("--record refused: the CSVs are synthetic-generator output")
    matches = loaded.matches
    if args.holdout_season is not None:
        matches = [m for m in matches if m.season < args.holdout_season]
        print(
            f"HOLDOUT: withheld {len(loaded.matches) - len(matches)} matches from seasons "
            f">= {args.holdout_season}; run once without it for the final verdict",
            file=sys.stderr,
        )
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    totals_models = [m.strip() for m in args.totals_models.split(",") if m.strip()]
    strategies = strategy_names(models, totals_models)
    prior, code = 0, ""
    if not synthetic:  # synthetic runs are never trusted, so they aren't trials
        code = strategy_code_fingerprint(
            settings, min_train_seasons=args.min_train_seasons, min_bets=args.min_bets
        )
        data = data_fingerprint(matches)
        conn = connect(settings.db_path)
        try:
            prior = prior_trials(conn, strategies, code, data)
            log_trials(conn, strategies, code=code, data=data, now=utc_now())
        finally:
            conn.close()
    report = run_backtest(
        matches,
        settings,
        models=models,
        min_train_seasons=args.min_train_seasons,
        min_bets=args.min_bets,
        synthetic=synthetic,
        totals_models=totals_models,
        prior_trials=prior,
        cache_dir=None if args.no_cache or synthetic else settings.db_path.parent / "cache",
    )
    print(render(report, settings=settings, ruin_sims=args.ruin_sims))
    if args.json:
        args.json.write_text(
            json.dumps(
                {
                    name: {"passed": g.passed, "checks": g.checks, **g.details}
                    for name, g in report.gates.items()
                },
                indent=2,
                default=str,
            )
        )
    if args.record:
        conn = connect(settings.db_path)
        try:
            now = utc_now()
            for gate in report.gates.values():
                record_gate(conn, gate, now=now)
        finally:
            conn.close()
        print(f"recorded {len(report.gates)} gate results to {settings.db_path}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

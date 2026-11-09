"""CLI: `python -m soccer_quant.arbforge {scan,close,settle,summary}`. Paper only.

- `scan`: find arbs and +EV bets in the stored odds and log every flag to
  the paper ledger. Nothing is ever placed anywhere.
- `close`: record closing lines for bets whose event has kicked off.
- `settle`: settle bets that have a final score (run the fetcher's `scores` first).
- `summary`: paper P&L, ROI, drawdown, CLV, and model-gate status.
- `report`: write a dated markdown report (ledger, attribution, gates,
  credits, today's flags, CLV drift alert) to `data/reports/`.
- `export`: write the full ledger to `data/exports/ledger.csv`.
- `correct`: supersede a wrong settlement with a new, reasoned row
  (`--bet-id N --result win|loss|push|void --reason "..."`); nothing is edited.
- `dump --file F` / `restore --file F`: the ledger as SQL text, so a
  scheduled cloud run can keep it on a git branch (restore never overwrites).
- `doctor`: read-only readiness check (key set, schema, history CSVs, odds
  freshness, credits, gate, ledger gaps; `--network` probes the data hosts).
- `verify`: replay every staked paper bet through a NautilusTrader backtest
  (backtest-only, ADR-0016) and check its fills and P&L against the ledger.

Fetching odds is separate: `python -m soccer_quant.arbforge.fetcher odds`.
"""

from __future__ import annotations

import argparse
import sqlite3
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.db import connect, utc_now
from soccer_quant.arbforge.paper import (
    attribution,
    capture_closing_lines,
    log_scan,
    settle_bets,
    summarize,
)
from soccer_quant.arbforge.scanner import scan
from soccer_quant.config.settings import load_settings

EV_METHOD_NAME = "consensus_ev"
"""The gate name under which the +EV-vs-consensus method's backtest result is
recorded. Until a passing row exists, EV flags are logged as untrusted."""


def gate_passed(conn: sqlite3.Connection, model_name: str) -> bool:
    """Whether the most recent backtest gate result for `model_name` passed."""
    row = conn.execute(
        """SELECT passed FROM model_gate_results WHERE model_name = ?
           ORDER BY evaluated_at DESC, gate_id DESC LIMIT 1""",
        (model_name,),
    ).fetchone()
    return bool(row and row["passed"])


def _fmt(value: float | None, pct: bool = True) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2%}" if pct else f"{value:.4f}"


def _doctor(settings: ArbForgeSettings, *, now: datetime, data_dir: Path, network: bool) -> int:
    """Read-only: the DB is opened read-only and never created or migrated."""
    from soccer_quant.arbforge.doctor import FAIL, diagnose, open_readonly, render

    probe = None
    if network:
        from soccer_quant.data.providers.http import HttpxClient

        http = HttpxClient("arbforge_doctor", timeout=10.0)

        def probe(url: str) -> int:
            return http.get(url).status_code

    conn = open_readonly(settings.db_path)
    try:
        checks = diagnose(conn, settings, now=now, data_dir=data_dir, probe=probe)
    finally:
        if conn is not None:
            conn.close()
    print(render(checks))
    return 1 if any(c.status == FAIL for c in checks) else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arbforge", description=__doc__)
    parser.add_argument(
        "command",
        choices=[
            "scan",
            "close",
            "settle",
            "summary",
            "verify",
            "report",
            "export",
            "doctor",
            "correct",
            "dump",
            "restore",
        ],
    )
    parser.add_argument(
        "--network",
        action="store_true",
        help="doctor: also GET the two allowed data hosts' front pages (no key sent)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data/football_data"),
        help="doctor: where the football-data.co.uk CSVs live",
    )
    parser.add_argument("--file", type=Path, help="dump: write SQL here; restore: read it")
    parser.add_argument("--bet-id", type=int, help="correct: the bet to re-settle")
    parser.add_argument("--result", choices=["win", "loss", "push", "void"], help="correct")
    parser.add_argument("--reason", help="correct: why (required, kept in the ledger)")
    args = parser.parse_args(argv)
    if args.command == "correct" and (args.bet_id is None or not args.result or not args.reason):
        parser.error("correct needs --bet-id, --result and --reason")
    settings = load_settings().arbforge
    now = utc_now()
    if args.command == "doctor":
        return _doctor(settings, now=now, data_dir=args.data_dir, network=args.network)
    if args.command in ("dump", "restore") and args.file is None:
        parser.error(f"{args.command} needs --file")
    if args.command == "restore":
        from soccer_quant.arbforge.db import restore_sql

        restore_sql(settings.db_path, args.file.read_text())
        print(f"restored {settings.db_path} from {args.file}")
        return 0
    conn = connect(settings.db_path)
    try:
        if args.command == "dump":
            from soccer_quant.arbforge.db import dump_sql

            args.file.write_text(dump_sql(conn))
            print(f"dumped {settings.db_path} to {args.file}")
            return 0
        if args.command == "correct":
            from soccer_quant.arbforge.paper import correct_settlement

            try:
                pnl = correct_settlement(
                    conn, args.bet_id, args.result, reason=args.reason, now=now
                )
            except ValueError as exc:
                print(f"refused: {exc}")
                return 1
            print(
                f"bet {args.bet_id} corrected to {args.result} pnl={pnl} (new row; original kept)"
            )
            return 0
        if args.command == "scan":
            trusted = gate_passed(conn, EV_METHOD_NAME)
            result = scan(conn, settings, now=now)
            logged = log_scan(conn, result, ev_trusted=trusted)
            print(f"books={result.books} markets={result.markets}")
            if result.halt:
                print(f"HALT: {result.halt}; +EV flags are logged with stake 0")
            for arb in result.arbs:
                legs = ", ".join(
                    f"{leg.outcome}@{leg.bookmaker} {leg.price_book.price_of(leg.outcome)} "
                    f"stake={stake}"
                    for leg, stake in zip(arb.legs, arb.sizing.stakes, strict=True)
                )
                print(
                    f"ARB  {arb.event.home_team} v {arb.event.away_team} {arb.market}"
                    f"{(' ' + arb.point) if arb.point else ''} margin={arb.margin:.2%} "
                    f"[{arb.sizing.reason}] {legs}"
                )
            for bet in result.ev_bets:
                print(
                    f"EV   {bet.event.home_team} v {bet.event.away_team} {bet.market}"
                    f"{(' ' + bet.point) if bet.point else ''} {bet.outcome}@{bet.bookmaker} "
                    f"{bet.price} ev={bet.expected_value:.2%} fair={bet.fair_probability:.3f} "
                    f"({bet.consensus_source}) stake={bet.sizing.stake} [{bet.sizing.reason}]"
                )
            print(
                f"logged new={logged.new_bets} duplicates={logged.duplicates} "
                f"ev_trusted={trusted}{'' if trusted else ' (EV method has not passed its gate)'}"
            )
        elif args.command == "close":
            report = capture_closing_lines(conn, settings, now=now)
            print(f"closing lines captured={report.captured} missing={report.missing}")
        elif args.command == "settle":
            print(f"settled={settle_bets(conn, now=now)}")
        elif args.command == "report":
            from soccer_quant.arbforge.report import clv_drift, write_report

            path = write_report(
                conn, settings, now=now, out_dir=settings.db_path.parent / "reports"
            )
            drift = clv_drift(conn)
            print(f"wrote {path}\nclv drift: {drift.message}")
            return 2 if drift.alert else 0
        elif args.command == "export":
            from soccer_quant.arbforge.paper import export_csv

            out = settings.db_path.parent / "exports" / "ledger.csv"
            print(f"exported {export_csv(conn, out)} bets to {out}")
        elif args.command == "verify":
            from soccer_quant.integrations.nautilus.betting import load_ledger_bets, replay

            bets = load_ledger_bets(conn)
            nt = replay(bets, starting_balance=settings.bankroll)
            ledger = summarize(conn, starting_bankroll=settings.bankroll)
            match = nt.consistent and nt.pnl == ledger.pnl
            print(
                f"nautilus fills={len(nt.fills)}/{len(bets)} unfilled={nt.unfilled} "
                f"settled={nt.settled} pnl={nt.pnl} ledger_pnl={ledger.pnl} "
                f"{'MATCH' if match else 'MISMATCH'}"
            )
            return 0 if match else 1
        else:
            s = summarize(conn, starting_bankroll=settings.bankroll)
            gate = "PASSED" if gate_passed(conn, EV_METHOD_NAME) else "NOT PASSED"
            print(
                f"flagged={s.flagged} staked={s.staked_bets} settled={s.settled_staked} "
                f"open={s.open_staked}\n"
                f"staked_total={s.total_staked} pnl={s.pnl} roi={_fmt(s.roi)} "
                f"bankroll={s.bankroll} max_drawdown={_fmt(s.max_drawdown)}\n"
                f"clv n={s.clv_count} avg={_fmt(s.avg_clv)} beat_close={_fmt(s.clv_beat_rate)} "
                f"missing_close={s.missing_closing}\n"
                f"sharp clv (EV at Pinnacle no-vig close) n={s.sharp_clv_count} "
                f"avg={_fmt(s.avg_sharp_clv)}\n"
                f"gate {EV_METHOD_NAME}: {gate}"
            )
            for seg in attribution(conn):
                print(
                    f"  {seg.segment:<28} flagged={seg.flagged:<4} settled={seg.settled:<4} "
                    f"pnl={seg.pnl} roi={_fmt(seg.roi)} avg_clv={_fmt(seg.avg_clv)}"
                )
    finally:
        conn.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

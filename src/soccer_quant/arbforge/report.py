"""Daily markdown report and CLV drift monitor for the paper ledger.

`python -m soccer_quant.arbforge report` writes `<reports_dir>/<YYYY-MM-DD>.md`
with paper P&L, ROI, drawdown, CLV, attribution, gate status, API credit
burn, the day's flags, and warnings: small samples, missing closing lines,
and CLV drift.

**CLV drift**: rolling mean CLV over the most recent `window` bets with a
closing line. A negative recent window, while the all-time mean is
positive, is the earliest sign that an edge is decaying (books adapting,
a model going stale) and is flagged as an ALERT long before P&L confirms it.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.db import to_iso
from soccer_quant.arbforge.paper import attribution, summarize


@dataclass(frozen=True, slots=True)
class ClvDrift:
    n: int
    all_time: float | None
    recent: float | None
    window: int
    alert: bool
    message: str


def clv_drift(conn: sqlite3.Connection, *, window: int = 50) -> ClvDrift:
    rows = conn.execute(
        """SELECT b.price, c.closing_price FROM paper_bets b
           JOIN bet_closing_lines c USING (bet_id) ORDER BY b.flagged_at, b.bet_id"""
    ).fetchall()
    clvs = [float(Decimal(r["price"]) / Decimal(r["closing_price"]) - 1) for r in rows]
    n = len(clvs)
    if n == 0:
        return ClvDrift(0, None, None, window, False, "no closing lines yet")
    all_time = sum(clvs) / n
    recent_vals = clvs[-window:]
    recent = sum(recent_vals) / len(recent_vals)
    if n < window:
        return ClvDrift(
            n, all_time, recent, window, False, f"only {n} bets with a close (< {window})"
        )
    alert = recent < 0 < all_time or (recent < 0 and all_time < 0)
    if recent < 0 < all_time:
        msg = f"ALERT: recent CLV {recent:+.2%} turned negative (all-time {all_time:+.2%})"
    elif recent < 0:
        msg = f"ALERT: CLV negative recently ({recent:+.2%}) and all-time ({all_time:+.2%})"
    else:
        msg = f"ok: recent CLV {recent:+.2%} (all-time {all_time:+.2%})"
    return ClvDrift(n, all_time, recent, window, alert, msg)


def _md(text: str) -> str:
    """API-supplied text in a markdown table cell: escape markdown syntax
    (including `|`, link brackets and backticks) and HTML, so a team name
    can't break the table or inject a link or markup."""
    for ch in "\\`*_[]|":
        text = text.replace(ch, "\\" + ch)
    return text.replace("<", "&lt;").replace(">", "&gt;").replace("\n", " ")


def _pct(v: float | None, digits: int = 2) -> str:
    return "n/a" if v is None else f"{v:+.{digits}%}"


def build_report(
    conn: sqlite3.Connection, settings: ArbForgeSettings, *, now: datetime, min_sample: int = 100
) -> str:
    s = summarize(conn, starting_bankroll=settings.bankroll)
    drift = clv_drift(conn)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today = conn.execute(
        """SELECT b.kind, e.home_team, e.away_team, b.market, b.point, b.outcome, b.bookmaker,
                  b.price, b.stake, b.expected_value, b.trusted
           FROM paper_bets b JOIN events e ON e.event_id = b.event_id
           WHERE b.flagged_at >= ? ORDER BY b.flagged_at""",
        (to_iso(day_start),),
    ).fetchall()
    usage = conn.execute(
        """SELECT COUNT(*) AS calls, MIN(credits_remaining) AS low, MAX(credits_remaining) AS high
           FROM api_fetches WHERE fetched_at >= ?""",
        (to_iso(now - timedelta(days=1)),),
    ).fetchone()

    def failed_checks(report_json: str) -> str:
        checks = json.loads(report_json).get("checks", {})
        return ", ".join(k for k, ok in checks.items() if not ok) or "-"

    gates = conn.execute(
        """SELECT g.model_name, g.passed, g.evaluated_at, g.report_json FROM model_gate_results g
           JOIN (SELECT model_name, MAX(gate_id) gid FROM model_gate_results GROUP BY model_name) l
             ON l.gid = g.gate_id ORDER BY g.model_name"""
    ).fetchall()

    warnings: list[str] = []
    if s.settled_staked < min_sample:
        warnings.append(
            f"Small sample: {s.settled_staked} settled staked bets (< {min_sample}). "
            "ROI is noise at this size; judge by CLV."
        )
    if s.missing_closing:
        warnings.append(f"{s.missing_closing} settled bets have no closing line (CLV unknown).")
    if drift.alert:
        warnings.append(drift.message)
    from soccer_quant.arbforge.scanner import drawdown_halt

    halt = drawdown_halt(conn, settings, start=settings.bankroll, now=now)
    if halt:
        warnings.append(f"Circuit breaker on ({halt}): new +EV flags are staked at 0.")
    if not any(r["passed"] for r in gates):
        warnings.append("No strategy has passed the trust gate: every flag is untrusted.")

    lines = [
        f"# ArbForge paper report: {now:%Y-%m-%d}",
        "",
        f"_Generated {now:%Y-%m-%d %H:%M} UTC. Paper trading only. No real bets._",
        "",
        "## Warnings",
        "",
        *([f"- {w}" for w in warnings] or ["- none"]),
        "",
        "## Ledger",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Bankroll | ${s.bankroll:.2f} (start ${settings.bankroll:.2f}) |",
        f"| P&L | ${s.pnl:.2f} |",
        f"| ROI (settled) | {_pct(s.roi)} |",
        f"| Max drawdown | {_pct(s.max_drawdown)} |",
        f"| Flagged / staked / settled / open | {s.flagged} / {s.staked_bets} / "
        f"{s.settled_staked} / {s.open_staked} |",
        f"| Avg CLV (n={s.clv_count}) | {_pct(s.avg_clv)} |",
        f"| Beat the close | {_pct(s.clv_beat_rate, 0)} |",
        f"| Sharp CLV, EV at Pinnacle close (n={s.sharp_clv_count}) | {_pct(s.avg_sharp_clv)} |",
        f"| CLV drift (last {drift.window}) | {drift.message} |",
        "",
        "## Where the edge comes from",
        "",
        "| Segment | Flagged | Settled | P&L | ROI | Avg CLV |",
        "|---|---:|---:|---:|---:|---:|",
        *[
            f"| {a.segment} | {a.flagged} | {a.settled} | ${a.pnl:.2f} | {_pct(a.roi)} | "
            f"{_pct(a.avg_clv)} |"
            for a in attribution(conn)
        ],
        "",
        "## Trust gate",
        "",
        "| Strategy | Verdict | Failed checks | Evaluated |",
        "|---|---|---|---|",
        *[
            f"| {r['model_name']} | {'PASS' if r['passed'] else 'FAIL'} | "
            f"{failed_checks(r['report_json'])} | {r['evaluated_at'][:16]} |"
            for r in gates
        ],
        *([] if gates else ["| (no backtest recorded) | | | |"]),
        "",
        "## API credits (last 24h)",
        "",
        f"{usage['calls']} calls; credits remaining "
        f"{usage['high'] if usage['high'] is not None else 'n/a'} -> "
        f"{usage['low'] if usage['low'] is not None else 'n/a'}.",
        "",
        f"## Flags today ({len(today)})",
        "",
        "| Type | Match | Pick | Price | Stake | EV | Trusted |",
        "|---|---|---|---:|---:|---:|---|",
        *[
            f"| {r['kind']} | {_md(r['home_team'])} v {_md(r['away_team'])} | {_md(r['market'])}"
            f"{(' ' + _md(r['point'])) if r['point'] else ''} {_md(r['outcome'])} @ "
            f"{_md(r['bookmaker'])} | "
            f"{r['price']} | ${Decimal(r['stake']):.2f} | {r['expected_value']:+.2%} | "
            f"{'yes' if r['trusted'] else 'no'} |"
            for r in today
        ],
        "",
    ]
    return "\n".join(lines)


def write_report(
    conn: sqlite3.Connection, settings: ArbForgeSettings, *, now: datetime, out_dir: Path
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{now:%Y-%m-%d}.md"
    path.write_text(build_report(conn, settings, now=now))
    return path

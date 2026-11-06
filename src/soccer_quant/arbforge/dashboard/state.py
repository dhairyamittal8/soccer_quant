"""The dashboard's JSON state, built from the SQLite store. Read-only.

Opportunities are recomputed with `scanner.scan` on every request but are
**not** logged. Logging is `python -m soccer_quant.arbforge scan`'s job, so
that refreshing a browser tab can't create ledger rows.
"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.doctor import diagnose
from soccer_quant.arbforge.fetcher.planner import (
    done_keys,
    kickoffs_from_db,
    last_credits_remaining,
    plan_fetches,
)
from soccer_quant.arbforge.models.report import calibration_bins
from soccer_quant.arbforge.oddsmath import format_american
from soccer_quant.arbforge.paper import attribution, summarize
from soccer_quant.arbforge.scanner import scan

EV_METHOD_NAME = "consensus_ev"


def _num(value: Decimal | float | None) -> float | None:
    return None if value is None else float(value)


def _gates(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT g.model_name, g.passed, g.evaluated_at, g.report_json
           FROM model_gate_results g
           JOIN (SELECT model_name, MAX(gate_id) AS gid FROM model_gate_results
                 GROUP BY model_name) latest ON latest.gid = g.gate_id
           ORDER BY g.model_name"""
    ).fetchall()
    out = []
    for r in rows:
        report = json.loads(r["report_json"])
        checks = report.get("checks", {})
        betting = report.get("betting", {})
        out.append(
            {
                "model": r["model_name"],
                "passed": bool(r["passed"]),
                "evaluated_at": r["evaluated_at"],
                "failed_checks": [k for k, ok in checks.items() if not ok],
                "log_loss": report.get("log_loss"),
                "constant_log_loss": report.get("constant_log_loss"),
                "market_log_loss": report.get("market_log_loss"),
                "n_bets": betting.get("n_bets"),
                "roi": betting.get("roi"),
                "avg_clv": betting.get("avg_clv"),
                "clv_p_value": (report.get("clv_t_test") or {}).get("p_value"),
                "clv_alpha": (report.get("clv_t_test") or {}).get("alpha"),
            }
        )
    return out


def reliability(conn: sqlite3.Connection, bins: int = 10) -> list[dict[str, float]]:
    """Flagged fair probability vs observed win rate on settled win/loss bets."""
    rows = conn.execute(
        """SELECT b.fair_probability AS p, s.result FROM paper_bets b
           JOIN effective_settlements s USING (bet_id) WHERE s.result IN ('win','loss')"""
    ).fetchall()
    pairs = [(float(r["p"]), 1.0 if r["result"] == "win" else 0.0) for r in rows]
    table, _ = calibration_bins(pairs, bins)
    return [
        {
            "lower": b.lower,
            "upper": b.upper,
            "n": b.n,
            "mean_p": b.mean_predicted,
            "rate": b.observed_rate,
        }
        for b in table
    ]


def clv_histogram(conn: sqlite3.Connection, *, width: float = 0.02) -> list[dict[str, float]]:
    """Counts of per-bet CLV (`price / closing - 1`) in `width`-wide bins."""
    rows = conn.execute(
        """SELECT b.price, c.closing_price FROM paper_bets b
           JOIN bet_closing_lines c USING (bet_id)"""
    ).fetchall()
    counts: dict[int, int] = {}
    for r in rows:
        clv = float(Decimal(r["price"]) / Decimal(r["closing_price"]) - 1)
        k = math.floor(clv / width)
        counts[k] = counts.get(k, 0) + 1
    return [
        {"lower": k * width, "upper": (k + 1) * width, "n": n} for k, n in sorted(counts.items())
    ]


def build_state(
    conn: sqlite3.Connection, settings: ArbForgeSettings, *, now: datetime
) -> dict[str, Any]:
    gates = _gates(conn)
    ev_trusted = any(g["model"] == EV_METHOD_NAME and g["passed"] for g in gates)
    result = scan(conn, settings, now=now)
    plan = plan_fetches(
        kickoffs_from_db(conn, now=now),
        now=now,
        settings=settings,
        credits_remaining=last_credits_remaining(conn),
        done=done_keys(conn),
    )
    summary = summarize(conn, starting_bankroll=settings.bankroll)
    last_fetch = conn.execute(
        "SELECT fetched_at, credits_remaining FROM api_fetches ORDER BY fetch_id DESC LIMIT 1"
    ).fetchone()
    recent = conn.execute(
        """SELECT b.bet_id, b.flagged_at, b.kind, e.home_team, e.away_team, b.market, b.point,
                  b.outcome, b.bookmaker, b.price, b.stake, b.expected_value,
                  b.probability_source, b.trusted, c.closing_price, s.result, s.pnl
           FROM paper_bets b JOIN events e ON e.event_id = b.event_id
           LEFT JOIN bet_closing_lines c ON c.bet_id = b.bet_id
           LEFT JOIN effective_settlements s ON s.bet_id = b.bet_id
           ORDER BY b.bet_id DESC LIMIT 50"""
    ).fetchall()
    readiness = [
        {"name": c.name, "status": c.status, "detail": c.detail, "fix": c.fix}
        for c in diagnose(conn, settings, now=now, data_dir=Path("."), history=False)
    ]
    return {
        "generated_at": now.isoformat(),
        "paper_only": True,
        "halt": result.halt,
        "readiness": readiness,
        "bankroll": {
            "start": float(settings.bankroll),
            "current": float(summary.bankroll),
            "max_bet": float(settings.max_stake),
            "kelly_fraction": settings.kelly_fraction,
        },
        "feed": {
            "last_fetch_at": last_fetch["fetched_at"] if last_fetch else None,
            "credits_remaining": last_fetch["credits_remaining"] if last_fetch else None,
            "books": result.books,
            "markets": result.markets,
        },
        "ev_trusted": ev_trusted,
        "arbs": [
            {
                "match": f"{a.event.home_team} v {a.event.away_team}",
                "kickoff": a.event.commence_time.isoformat(),
                "market": a.market + (f" {a.point}" if a.point else ""),
                "margin": a.margin,
                "alive": a.sizing.alive and not a.suspect,
                "suspect": list(a.suspect),
                "reason": a.sizing.reason,
                "profit": _num(a.sizing.worst_case_profit),
                "legs": [
                    {
                        "outcome": leg.outcome,
                        "book": leg.bookmaker,
                        "price": float(leg.price_book.price_of(leg.outcome)),
                        "american": format_american(leg.price_book.price_of(leg.outcome)),
                        "stake": float(stake),
                    }
                    for leg, stake in zip(a.legs, a.sizing.stakes, strict=True)
                ],
            }
            for a in result.arbs
        ],
        "ev_bets": [
            {
                "match": f"{b.event.home_team} v {b.event.away_team}",
                "kickoff": b.event.commence_time.isoformat(),
                "market": b.market + (f" {b.point}" if b.point else ""),
                "outcome": b.outcome,
                "book": b.bookmaker,
                "price": float(b.price),
                "american": format_american(b.price),
                "fair_probability": b.fair_probability,
                "ev": b.expected_value,
                "source": b.consensus_source,
                "stake": float(b.sizing.stake),
                "reason": b.sizing.reason,
                "suspect": b.suspect,
                "steam": (
                    None
                    if (tag := result.steam.get(i)) is None
                    else {"delta": tag.move.delta, "stale": tag.stale}
                ),
            }
            for i, b in enumerate(result.ev_bets)
        ],
        "ledger": {
            "flagged": summary.flagged,
            "staked_bets": summary.staked_bets,
            "settled": summary.settled_staked,
            "open": summary.open_staked,
            "total_staked": float(summary.total_staked),
            "pnl": float(summary.pnl),
            "roi": summary.roi,
            "max_drawdown": summary.max_drawdown,
            "clv_count": summary.clv_count,
            "avg_clv": summary.avg_clv,
            "clv_beat_rate": summary.clv_beat_rate,
            "avg_sharp_clv": summary.avg_sharp_clv,
            "sharp_clv_count": summary.sharp_clv_count,
            "missing_closing": summary.missing_closing,
            "equity_curve": [[t, float(v)] for t, v in summary.equity_curve],
        },
        "recent_bets": [
            {
                "id": r["bet_id"],
                "flagged_at": r["flagged_at"],
                "kind": r["kind"],
                "match": f"{r['home_team']} v {r['away_team']}",
                "market": r["market"] + (f" {r['point']}" if r["point"] else ""),
                "selection": r["outcome"],
                "book": r["bookmaker"],
                "price": float(r["price"]),
                "american": format_american(Decimal(r["price"])),
                "stake": float(r["stake"]),
                "ev": r["expected_value"],
                "source": r["probability_source"],
                "trusted": bool(r["trusted"]),
                "closing_price": float(r["closing_price"]) if r["closing_price"] else None,
                "result": r["result"],
                "pnl": float(r["pnl"]) if r["pnl"] is not None else None,
            }
            for r in recent
        ],
        "gates": gates,
        "attribution": [
            {
                "segment": a.segment,
                "flagged": a.flagged,
                "settled": a.settled,
                "pnl": float(a.pnl),
                "roi": a.roi,
                "avg_clv": a.avg_clv,
                "clv_count": a.clv_count,
            }
            for a in attribution(conn)
        ],
        "plan": [
            {"at": f.at.isoformat(), "sport": f.sport_key, "kind": f.kind, "credits": f.credits}
            for f in plan.fetches[:12]
        ],
        "plan_dropped": len(plan.dropped),
        "plan_credits": plan.credits,
        "plan_budget": plan.budget,
        "reliability": reliability(conn),
        "clv_hist": clv_histogram(conn),
    }

"""Drawdown circuit breaker (backlog #37)."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from decimal import Decimal

from soccer_quant.arbforge import db
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.paper import correct_settlement
from soccer_quant.arbforge.scanner import breaker_state, scan
from soccer_quant.arbforge.sizing.breaker import CircuitBreaker

from .helpers import NOW, add_book, add_event, h2h

S = ArbForgeSettings()


def settle(conn: sqlite3.Connection, n: int, pnl: str) -> None:
    conn.execute(
        """INSERT INTO paper_bets (flagged_at, kind, group_id, event_id, bookmaker, market,
           outcome, point, price, stake, fair_probability, expected_value,
           probability_source, trusted, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            db.to_iso(NOW - timedelta(days=10 - n)),
            "ev",
            f"old{n}",
            "old",
            "fanduel",
            "h2h",
            "X",
            "",
            "2.0",
            "5",
            0.5,
            0.05,
            "sharp:pinnacle",
            1,
            "test",
        ),
    )
    bet_id = conn.execute("SELECT MAX(bet_id) FROM paper_bets").fetchone()[0]
    conn.execute(
        "INSERT INTO bet_settlements VALUES (?,?,?,?)",
        (
            bet_id,
            "win" if Decimal(pnl) > 0 else "loss",
            pnl,
            db.to_iso(NOW - timedelta(days=9 - n)),
        ),
    )


def ledger(*pnls: str) -> sqlite3.Connection:
    conn = db.connect(":memory:")
    add_event(conn)
    add_event(conn, "old", NOW - timedelta(days=20))
    for i, p in enumerate(pnls):
        settle(conn, i, p)
    add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
    add_book(conn, "betmgm", h2h("2.60", "3.40", "3.50"))
    conn.commit()
    return conn


def test_breaker_trips_and_cools_down() -> None:
    from datetime import UTC, datetime

    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    br = CircuitBreaker.from_settings(S, Decimal(100))
    br.update(t0, Decimal(120))
    br.update(t0 + timedelta(days=1), Decimal(85))  # 70% of 120 = 84: still fine
    assert br.reason(t0 + timedelta(days=1)) is None
    br.update(t0 + timedelta(days=2), Decimal(83))
    reason = br.reason(t0 + timedelta(days=3))
    assert reason is not None
    assert "drawdown halt" in reason
    assert br.reason(t0 + timedelta(days=15)) is not None  # 13 days in
    assert br.reason(t0 + timedelta(days=16)) is None  # 14-day cooldown over
    assert br.peak == Decimal(83)  # peak reset: a further 30% leg down re-trips
    br.update(t0 + timedelta(days=20), Decimal(57))
    assert br.reason(t0 + timedelta(days=20)) is not None


def test_ledger_state_uses_effective_settlements() -> None:
    br = breaker_state(ledger("20", "-40"), S, Decimal(100))
    assert br.peak == Decimal(120)
    assert br.bankroll == Decimal(80)


def test_scan_zeroes_ev_stakes_when_halted() -> None:
    healthy = scan(ledger("20", "-10"), S, now=NOW)
    assert healthy.halt is None
    assert any(b.sizing.stake > 0 for b in healthy.ev_bets)

    halted = scan(ledger("20", "-40"), S, now=NOW)
    assert halted.halt is not None
    assert halted.ev_bets  # still flagged, so CLV keeps being measured
    assert all(b.sizing.stake == 0 for b in halted.ev_bets)
    assert any("drawdown halt" in b.sizing.reason for b in halted.ev_bets)


def test_a_correction_can_lift_the_halt() -> None:
    conn = ledger("20", "-40")
    assert scan(conn, S, now=NOW).halt is not None
    correct_settlement(conn, 2, "void", reason="wrong score feed", now=NOW)
    assert scan(conn, S, now=NOW).halt is None


def test_dip_inside_one_settlement_batch_does_not_trip() -> None:
    """Review 4 #1: arb legs settle together; leg order mustn't matter."""
    conn = db.connect(":memory:")
    add_event(conn, "old", NOW - timedelta(days=20))
    when = db.to_iso(NOW - timedelta(days=1))
    for n, pnl in enumerate(["-40", "15.5"]):  # 100 -> 60 -> 75.5 within one batch
        conn.execute(
            """INSERT INTO paper_bets (flagged_at, kind, group_id, event_id, bookmaker, market,
               outcome, point, price, stake, fair_probability, expected_value,
               probability_source, trusted, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                when,
                "arb",
                "g",
                "old",
                f"b{n}",
                "h2h",
                f"X{n}",
                "",
                "2.0",
                "40",
                0.5,
                0.0,
                "sharp:pinnacle",
                1,
                "t",
            ),
        )
        conn.execute(
            "INSERT INTO bet_settlements VALUES (?,?,?,?)",
            (n + 1, "loss" if pnl.startswith("-") else "win", pnl, when),
        )
    br = breaker_state(conn, S, Decimal(100))
    assert br.bankroll == Decimal("75.5")
    assert br.reason(NOW) is None

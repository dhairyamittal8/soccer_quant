"""Shared helpers for writing events and quotes straight into an ArbForge DB."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from soccer_quant.arbforge import db

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
KICKOFF = NOW + timedelta(days=1)


def add_event(conn: sqlite3.Connection, eid: str = "e1", kickoff: datetime = KICKOFF) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO events VALUES (?,?,?,?,?)",
        (eid, "soccer_epl", db.to_iso(kickoff), "Home", "Away"),
    )


def add_fetch(conn: sqlite3.Connection, at: datetime) -> int:
    cur = conn.execute(
        "INSERT INTO api_fetches (fetched_at, endpoint, sport_key, status_code) VALUES (?,?,?,?)",
        (db.to_iso(at), "odds", "soccer_epl", 200),
    )
    assert cur.lastrowid is not None
    return cur.lastrowid


def add_book(
    conn: sqlite3.Connection,
    book: str,
    prices: dict[str, str],
    *,
    eid: str = "e1",
    market: str = "h2h",
    point: str = "",
    at: datetime = NOW - timedelta(minutes=5),
    book_update: datetime | None = None,
) -> None:
    fid = add_fetch(conn, at)
    for outcome, price in prices.items():
        conn.execute(
            """INSERT INTO quotes (fetch_id, event_id, bookmaker, market, outcome, point, price,
               book_last_update, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                fid,
                eid,
                book,
                market,
                outcome,
                point,
                price,
                db.to_iso(book_update or at),
                db.to_iso(at),
            ),
        )


def h2h(home: str, draw: str, away: str) -> dict[str, str]:
    return {"Home": home, "Draw": draw, "Away": away}

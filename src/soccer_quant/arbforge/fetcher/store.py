"""Persist fetch results into the ArbForge SQLite store. Idempotent."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from soccer_quant.arbforge.db import to_iso
from soccer_quant.arbforge.fetcher.normalize import EventRow, NormalizedOdds, ScoreRow
from soccer_quant.arbforge.fetcher.odds_api import ApiResult


@dataclass(frozen=True, slots=True)
class IngestSummary:
    fetch_id: int
    events: int
    quotes_inserted: int
    quotes_duplicate: int
    rejected: int


def record_fetch(
    conn: sqlite3.Connection, result: ApiResult, *, fetched_at: datetime, event_count: int
) -> int:
    cur = conn.execute(
        """INSERT INTO api_fetches (fetched_at, endpoint, sport_key, status_code,
           credits_used, credits_remaining, credits_last, event_count)
           VALUES (?,?,?,?,?,?,?,?)""",
        (
            to_iso(fetched_at),
            result.endpoint,
            result.sport_key,
            result.status_code,
            result.usage.used,
            result.usage.remaining,
            result.usage.last,
            event_count,
        ),
    )
    assert cur.lastrowid is not None
    return cur.lastrowid


def upsert_event(conn: sqlite3.Connection, event: EventRow) -> None:
    # Kickoffs get rescheduled, so the latest fetch wins for commence_time. Team
    # names are kept from the first sighting: paper_bets.outcome stores the
    # name as flagged, and settlement matches on it (review 3 #1: a rename
    # turned winning bets into losses).
    conn.execute(
        """INSERT INTO events (event_id, sport_key, commence_time, home_team, away_team)
           VALUES (?,?,?,?,?)
           ON CONFLICT(event_id) DO UPDATE SET commence_time = excluded.commence_time""",
        (
            event.event_id,
            event.sport_key,
            to_iso(event.commence_time),
            event.home_team,
            event.away_team,
        ),
    )


def ingest_odds(
    conn: sqlite3.Connection,
    result: ApiResult,
    normalized: NormalizedOdds,
    *,
    fetched_at: datetime,
) -> IngestSummary:
    with conn:
        fetch_id = record_fetch(
            conn, result, fetched_at=fetched_at, event_count=len(normalized.events)
        )
        for event in normalized.events:
            upsert_event(conn, event)
        inserted = 0
        for q in normalized.quotes:
            key = (
                q.event_id,
                q.bookmaker,
                q.market,
                q.outcome,
                q.point,
                to_iso(q.book_last_update),
                str(q.price),
            )
            # price is part of the key: a changed price with an unchanged
            # last_update is a new quote, not a duplicate (review 2 #3).
            cur = conn.execute(
                """INSERT OR IGNORE INTO quotes (fetch_id, event_id, bookmaker, market, outcome,
                   point, price, book_last_update, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                (fetch_id, *key[:5], key[6], key[5], to_iso(fetched_at)),
            )
            inserted += cur.rowcount
            if cur.rowcount == 0:
                # Unchanged price seen again: record that this fetch observed it.
                conn.execute(
                    """INSERT OR IGNORE INTO quote_observations (quote_id, fetch_id, fetched_at)
                       SELECT quote_id, ?, ? FROM quotes
                       WHERE event_id=? AND bookmaker=? AND market=? AND outcome=? AND point=?
                         AND book_last_update=? AND price=?""",
                    (fetch_id, to_iso(fetched_at), *key),
                )
    return IngestSummary(
        fetch_id=fetch_id,
        events=len(normalized.events),
        quotes_inserted=inserted,
        quotes_duplicate=len(normalized.quotes) - inserted,
        rejected=len(normalized.rejected),
    )


def ingest_scores(
    conn: sqlite3.Connection,
    result: ApiResult,
    scores: list[ScoreRow],
    *,
    fetched_at: datetime,
) -> int:
    """Store final scores. A result, once recorded, is never overwritten.
    Returns the number of new results."""
    new = 0
    with conn:
        record_fetch(conn, result, fetched_at=fetched_at, event_count=len(scores))
        for row in scores:
            upsert_event(conn, row.event)
            cur = conn.execute(
                "INSERT OR IGNORE INTO results VALUES (?,?,?,?)",
                (row.event.event_id, row.home_score, row.away_score, to_iso(fetched_at)),
            )
            new += cur.rowcount
    return new


def ingest_events(
    conn: sqlite3.Connection, result: ApiResult, events: list[EventRow], *, fetched_at: datetime
) -> int:
    """Upsert event metadata (kickoff times) from the free events endpoint."""
    with conn:
        record_fetch(conn, result, fetched_at=fetched_at, event_count=len(events))
        for event in events:
            upsert_event(conn, event)
    return len(events)

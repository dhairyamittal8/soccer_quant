"""Sharp line movement ("steam") and stale soft lines, from stored snapshots.

A **sharp move** means the sharp book's no-vig probability for an outcome
changed by at least `min_move` (absolute) between two of its snapshots inside
`window`. A soft-book +EV price is **stale** when that book's quote was
last updated *before* the sharp move that created the gap. The book simply
hasn't reacted yet, which is the classic, most reliable kind of +EV.

Read-only over `quotes`. Uses the same Shin de-vig as the EV scanner.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from soccer_quant.arbforge.db import from_iso, to_iso
from soccer_quant.arbforge.scanner.books import EventInfo, expected_outcomes
from soccer_quant.arbforge.scanner.ev import EvOpportunity, shin_devig


@dataclass(frozen=True, slots=True)
class SharpMove:
    event_id: str
    market: str
    point: str
    outcome: str
    bookmaker: str
    prob_before: float
    prob_after: float
    moved_at: datetime
    """Sharp book's `book_last_update` of the later snapshot."""

    @property
    def delta(self) -> float:
        return self.prob_after - self.prob_before


def sharp_moves(
    conn: sqlite3.Connection,
    *,
    now: datetime,
    sharp_books: tuple[str, ...],
    window: timedelta = timedelta(hours=6),
    min_move: float = 0.02,
) -> list[SharpMove]:
    """Largest-to-latest sharp moves per outcome within `window` before `now`."""
    if not sharp_books:
        return []
    marks = ",".join("?" for _ in sharp_books)
    rows = conn.execute(
        f"""SELECT q.event_id, q.bookmaker, q.market, q.point, q.outcome, q.price,
                   q.book_last_update, e.home_team, e.away_team, e.sport_key, e.commence_time
            FROM quotes q JOIN events e ON e.event_id = q.event_id
            WHERE q.bookmaker IN ({marks}) AND q.fetched_at <= ? AND q.fetched_at >= ?
              AND e.commence_time > ?
            ORDER BY q.book_last_update""",
        (*sharp_books, to_iso(now), to_iso(now - window), to_iso(now)),
    ).fetchall()
    # (event, market, point, book) -> book_last_update -> {outcome: price}
    snaps: dict[tuple[str, str, str, str], dict[str, dict[str, Decimal]]] = {}
    teams: dict[str, tuple[str, str]] = {}
    for r in rows:
        key = (r["event_id"], r["market"], r["point"], r["bookmaker"])
        snaps.setdefault(key, {}).setdefault(r["book_last_update"], {})[r["outcome"]] = Decimal(
            r["price"]
        )
        teams[r["event_id"]] = (r["home_team"], r["away_team"])

    moves: list[SharpMove] = []
    for (event_id, market, point, book), by_time in snaps.items():
        home, away = teams[event_id]
        info = EventInfo(event_id, "", now, home, away)
        wanted = expected_outcomes(market, info)
        if wanted is None:
            continue
        complete = [
            (stamp, shin_devig(tuple(prices[o] for o in wanted)))
            for stamp, prices in sorted(by_time.items())
            if set(prices) == set(wanted)
        ]
        if len(complete) < 2:
            continue
        (_, first), (_, last) = complete[0], complete[-1]
        for i, outcome in enumerate(wanted):
            if abs(last[i] - first[i]) >= min_move:
                # When the move happened: the first snapshot past the threshold,
                # not the latest tick (a later small tick must not reset it).
                crossed = next(
                    stamp for stamp, probs in complete if abs(probs[i] - first[i]) >= min_move
                )
                moves.append(
                    SharpMove(
                        event_id=event_id,
                        market=market,
                        point=point,
                        outcome=outcome,
                        bookmaker=book,
                        prob_before=first[i],
                        prob_after=last[i],
                        moved_at=from_iso(crossed),
                    )
                )
    return moves


@dataclass(frozen=True, slots=True)
class SteamTag:
    move: SharpMove
    stale: bool
    """True if the soft book's quote predates the sharp move it disagrees with."""


def tag_ev_bets(
    conn: sqlite3.Connection,
    bets: list[EvOpportunity],
    moves: list[SharpMove],
    *,
    now: datetime | None = None,
) -> dict[int, SteamTag]:
    """Index into `bets` -> steam tag, for EV bets whose outcome the sharp
    book moved *toward* (prob up)."""
    by_key = {(m.event_id, m.market, m.point, m.outcome): m for m in moves if m.delta > 0}
    tags: dict[int, SteamTag] = {}
    for i, bet in enumerate(bets):
        move = by_key.get((bet.event.event_id, bet.market, bet.point, bet.outcome))
        if move is None:
            continue
        row = conn.execute(
            """SELECT MAX(book_last_update) AS upd FROM quotes
               WHERE event_id=? AND bookmaker=? AND market=? AND point=? AND outcome=?
                 AND fetched_at <= ?""",
            (
                bet.event.event_id,
                bet.bookmaker,
                bet.market,
                bet.point,
                bet.outcome,
                to_iso(now) if now else "9999",
            ),
        ).fetchone()
        stale = row["upd"] is not None and from_iso(row["upd"]) < move.moved_at
        tags[i] = SteamTag(move=move, stale=stale)
    return tags

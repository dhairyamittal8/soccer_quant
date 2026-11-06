"""Assemble complete, fresh market books from stored quotes.

A *market book* is one bookmaker's latest prices for every outcome of one
(event, market, point). Only complete books are used. A soccer h2h book
missing its Draw price, or a totals book with only one side, would make
`sum(1/price)` look like an arb when it isn't.

Staleness rules (CLAUDE.md rule 8: report, don't guess):

- Events that have already kicked off are excluded. ArbForge is pre-match only.
- Quotes fetched more than `max_quote_age` before `now` are excluded.
- Within a book, the outcomes' book-side update times must be within
  `max_quote_age` of each other, so a price isn't paired with one that
  moved long ago.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from soccer_quant.arbforge.db import from_iso, to_iso
from soccer_quant.arbforge.fetcher.normalize import DRAW
from soccer_quant.arbforge.oddsmath import commission_adjusted


@dataclass(frozen=True, slots=True)
class EventInfo:
    event_id: str
    sport_key: str
    commence_time: datetime
    home_team: str
    away_team: str


@dataclass(frozen=True, slots=True)
class MarketBook:
    event: EventInfo
    market: str
    point: str
    bookmaker: str
    outcomes: tuple[str, ...]
    prices: tuple[Decimal, ...]
    """Same order as `outcomes`."""
    oldest_update: datetime
    fetched_at: datetime

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.event.event_id, self.market, self.point)

    def price_of(self, outcome: str) -> Decimal:
        return self.prices[self.outcomes.index(outcome)]


def expected_outcomes(market: str, event: EventInfo) -> tuple[str, ...] | None:
    """Canonical outcome order for markets the scanner understands, or None to skip."""
    if market == "h2h":
        return (event.home_team, DRAW, event.away_team)
    if market == "totals":
        return ("Over", "Under")
    if market == "btts":
        return ("Yes", "No")
    return None


def effective_price(
    price: Decimal, bookmaker: str, commissions: Mapping[str, float] | None
) -> Decimal:
    rate = (commissions or {}).get(bookmaker)
    if not rate:
        return price
    return commission_adjusted(price, Decimal(str(rate))).quantize(Decimal("0.0001"))


def load_books(
    conn: sqlite3.Connection,
    *,
    now: datetime,
    max_quote_age: timedelta,
    as_of: datetime | None = None,
    commissions: Mapping[str, float] | None = None,
) -> list[MarketBook]:
    """Latest complete, fresh book per (event, market, point, bookmaker).

    `as_of` (defaults to `now`) limits quotes to those fetched at or before it.
    The paper ledger uses this to reconstruct the closing line at kickoff.

    `commissions` converts exchange prices to effective (net-of-commission)
    odds. The returned `prices` are what a paper bet would actually be worth.
    """
    cutoff_time = as_of or now
    rows = conn.execute(
        """
        SELECT q.event_id, q.bookmaker, q.market, q.outcome, q.point, q.price,
               q.book_last_update, q.fetched_at,
               e.sport_key, e.commence_time, e.home_team, e.away_team
        FROM quotes q
        JOIN events e ON e.event_id = q.event_id
        WHERE q.fetched_at <= :cutoff
          AND q.fetched_at >= :oldest
          AND e.commence_time > :now
          AND q.quote_id = (
              SELECT q2.quote_id FROM quotes q2
              WHERE q2.event_id = q.event_id AND q2.bookmaker = q.bookmaker
                AND q2.market = q.market AND q2.outcome = q.outcome AND q2.point = q.point
                AND q2.fetched_at <= :cutoff
              ORDER BY q2.fetched_at DESC, q2.book_last_update DESC, q2.quote_id DESC
              LIMIT 1)
        """,
        {
            "cutoff": to_iso(cutoff_time),
            "oldest": to_iso(cutoff_time - max_quote_age),
            "now": to_iso(now),
        },
    ).fetchall()

    grouped: dict[tuple[str, str, str, str], list[sqlite3.Row]] = {}
    events: dict[str, EventInfo] = {}
    for r in rows:
        grouped.setdefault((r["event_id"], r["market"], r["point"], r["bookmaker"]), []).append(r)
        events.setdefault(
            r["event_id"],
            EventInfo(
                event_id=r["event_id"],
                sport_key=r["sport_key"],
                commence_time=from_iso(r["commence_time"]),
                home_team=r["home_team"],
                away_team=r["away_team"],
            ),
        )

    books: list[MarketBook] = []
    for (event_id, market, point, bookmaker), group in sorted(grouped.items()):
        event = events[event_id]
        wanted = expected_outcomes(market, event)
        if wanted is None:
            continue
        by_outcome = {r["outcome"]: r for r in group}
        if set(by_outcome) != set(wanted):
            continue
        updates = [from_iso(by_outcome[o]["book_last_update"]) for o in wanted]
        if max(updates) - min(updates) > max_quote_age:
            continue
        books.append(
            MarketBook(
                event=event,
                market=market,
                point=point,
                bookmaker=bookmaker,
                outcomes=wanted,
                prices=tuple(
                    effective_price(Decimal(by_outcome[o]["price"]), bookmaker, commissions)
                    for o in wanted
                ),
                oldest_update=min(updates),
                fetched_at=max(from_iso(by_outcome[o]["fetched_at"]) for o in wanted),
            )
        )
    return books


def group_by_market(books: list[MarketBook]) -> dict[tuple[str, str, str], list[MarketBook]]:
    out: dict[tuple[str, str, str], list[MarketBook]] = {}
    for b in books:
        out.setdefault(b.key, []).append(b)
    return out

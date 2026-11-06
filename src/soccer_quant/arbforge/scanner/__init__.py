"""Arbitrage and +EV detection over fresh, complete market books."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.scanner.arbs import ArbLeg, ArbOpportunity, find_arbs
from soccer_quant.arbforge.scanner.books import (
    EventInfo,
    MarketBook,
    expected_outcomes,
    group_by_market,
    load_books,
)
from soccer_quant.arbforge.scanner.ev import (
    Consensus,
    EvOpportunity,
    find_ev_bets,
    median_consensus,
    sharp_consensus,
    shin_devig,
)


@dataclass(frozen=True, slots=True)
class ScanResult:
    scanned_at: datetime
    books: int
    markets: int
    arbs: tuple[ArbOpportunity, ...]
    ev_bets: tuple[EvOpportunity, ...]


def scan(conn: sqlite3.Connection, settings: ArbForgeSettings, *, now: datetime) -> ScanResult:
    books = load_books(
        conn, now=now, max_quote_age=timedelta(minutes=settings.max_quote_age_minutes)
    )
    return ScanResult(
        scanned_at=now,
        books=len(books),
        markets=len(group_by_market(books)),
        arbs=tuple(find_arbs(books, settings)),
        ev_bets=tuple(find_ev_bets(books, settings)),
    )


__all__ = [
    "ArbLeg",
    "ArbOpportunity",
    "Consensus",
    "EvOpportunity",
    "EventInfo",
    "MarketBook",
    "ScanResult",
    "expected_outcomes",
    "find_arbs",
    "find_ev_bets",
    "group_by_market",
    "load_books",
    "median_consensus",
    "scan",
    "sharp_consensus",
    "shin_devig",
]

"""Arbitrage and +EV detection over fresh, complete market books."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal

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
from soccer_quant.arbforge.scanner.movement import SharpMove, SteamTag, sharp_moves, tag_ev_bets
from soccer_quant.arbforge.sizing import apply_fixture_cap


@dataclass(frozen=True, slots=True)
class ScanResult:
    scanned_at: datetime
    books: int
    markets: int
    arbs: tuple[ArbOpportunity, ...]
    ev_bets: tuple[EvOpportunity, ...]
    steam: Mapping[int, SteamTag] = field(default_factory=dict)
    """Index into `ev_bets` -> sharp-move context (stale soft line or not)."""


def scan(conn: sqlite3.Connection, settings: ArbForgeSettings, *, now: datetime) -> ScanResult:
    books = load_books(
        conn,
        now=now,
        max_quote_age=timedelta(minutes=settings.max_quote_age_minutes),
        commissions=settings.commissions,
    )
    ev_bets = _cap_fixture_exposure(conn, find_ev_bets(books, settings), settings)
    moves = sharp_moves(conn, now=now, sharp_books=settings.sharp_books)
    return ScanResult(
        scanned_at=now,
        books=len(books),
        markets=len(group_by_market(books)),
        arbs=tuple(find_arbs(books, settings)),
        ev_bets=tuple(ev_bets),
        steam=tag_ev_bets(conn, ev_bets, moves),
    )


def open_exposure(conn: sqlite3.Connection) -> dict[str, Decimal]:
    """Staked, unsettled, non-arb paper exposure per event."""
    rows = conn.execute(
        """SELECT b.event_id, b.stake FROM paper_bets b
           LEFT JOIN bet_settlements s ON s.bet_id = b.bet_id
           WHERE s.bet_id IS NULL AND b.kind = 'ev'"""
    ).fetchall()
    out: dict[str, Decimal] = {}
    for r in rows:
        out[r["event_id"]] = out.get(r["event_id"], Decimal(0)) + Decimal(r["stake"])
    return out


def _cap_fixture_exposure(
    conn: sqlite3.Connection, bets: list[EvOpportunity], settings: ArbForgeSettings
) -> list[EvOpportunity]:
    """Apply the per-fixture cap in EV order (`bets` arrive sorted by EV).
    Bets already in the ledger at the same price don't count twice: they
    are de-duplicated at logging time, so only *other* open exposure counts."""
    logged = {
        (r["event_id"], r["bookmaker"], r["market"], r["point"], r["outcome"], r["price"])
        for r in conn.execute(
            """SELECT b.event_id, b.bookmaker, b.market, b.point, b.outcome, b.price
               FROM paper_bets b LEFT JOIN bet_settlements s ON s.bet_id = b.bet_id
               WHERE s.bet_id IS NULL AND b.kind = 'ev'"""
        ).fetchall()
    }
    exposure = open_exposure(conn)
    for b in bets:
        key = (b.event.event_id, b.bookmaker, b.market, b.point, b.outcome, str(b.price))
        if key in logged:
            exposure[b.event.event_id] -= b.sizing.stake
    capped = apply_fixture_cap(
        [(b.event.event_id, b.sizing.stake) for b in bets],
        open_exposure=exposure,
        settings=settings,
    )
    out = []
    for b, stake in zip(bets, capped, strict=True):
        if stake == b.sizing.stake:
            out.append(b)
            continue
        reason = (
            "dropped by fixture cap"
            if stake == 0
            else f"shrunk by fixture cap from {b.sizing.stake}"
        )
        out.append(replace(b, sizing=replace(b.sizing, stake=stake, reason=reason)))
    return out


__all__ = [
    "ArbLeg",
    "ArbOpportunity",
    "Consensus",
    "EvOpportunity",
    "EventInfo",
    "MarketBook",
    "ScanResult",
    "SharpMove",
    "SteamTag",
    "expected_outcomes",
    "find_arbs",
    "find_ev_bets",
    "group_by_market",
    "load_books",
    "median_consensus",
    "open_exposure",
    "scan",
    "sharp_consensus",
    "sharp_moves",
    "shin_devig",
    "tag_ev_bets",
]

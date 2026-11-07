"""Arbitrage and +EV detection over fresh, complete market books."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.db import from_iso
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
from soccer_quant.arbforge.sizing import apply_fixture_cap, floor_to_step
from soccer_quant.arbforge.sizing.breaker import CircuitBreaker


@dataclass(frozen=True, slots=True)
class ScanResult:
    scanned_at: datetime
    books: int
    markets: int
    arbs: tuple[ArbOpportunity, ...]
    ev_bets: tuple[EvOpportunity, ...]
    steam: Mapping[int, SteamTag] = field(default_factory=dict)
    """Index into `ev_bets` -> sharp-move context (stale soft line or not)."""
    halt: str | None = None
    """Why +EV staking is halted (drawdown circuit breaker), or None."""


def scan(conn: sqlite3.Connection, settings: ArbForgeSettings, *, now: datetime) -> ScanResult:
    """Sizing uses the live paper bankroll (start + settled P&L), so the 5%
    per-bet cap and the fixture cap stay correct after wins and drawdowns."""
    start = settings.bankroll
    live = current_bankroll(conn, start)
    settings = settings.model_copy(update={"bankroll": max(live, Decimal("0.01"))})
    books = load_books(
        conn,
        now=now,
        max_quote_age=timedelta(minutes=settings.max_quote_age_minutes),
        commissions=settings.commissions,
    )
    ev_bets = _cap_fixture_exposure(conn, find_ev_bets(books, settings), settings)
    halt = drawdown_halt(conn, settings, start=start, now=now)
    if halt:
        ev_bets = [
            (
                replace(b, sizing=replace(b.sizing, stake=Decimal(0), reason=halt))
                if b.sizing.stake > 0
                else b
            )
            for b in ev_bets
        ]
    moves = sharp_moves(conn, now=now, sharp_books=settings.sharp_books)
    return ScanResult(
        scanned_at=now,
        books=len(books),
        markets=len(group_by_market(books)),
        arbs=tuple(find_arbs(books, settings)),
        ev_bets=tuple(ev_bets),
        steam=tag_ev_bets(conn, ev_bets, moves, now=now),
        halt=halt,
    )


def open_exposure(conn: sqlite3.Connection) -> dict[str, Decimal]:
    """Staked, unsettled, non-arb paper exposure per event."""
    rows = conn.execute(
        """SELECT b.event_id, b.stake FROM paper_bets b
           LEFT JOIN effective_settlements s ON s.bet_id = b.bet_id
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

    A bet already in the ledger (same event, book, market, point, outcome and
    price) keeps its **logged** stake. It will be de-duplicated at logging
    time, and its exposure is already in `open_exposure`, so it neither
    consumes nor frees room. Only genuinely new proposals are capped,
    against the true ledger exposure.
    """
    logged: dict[tuple[str, str, str, str, str, str], Decimal] = {}
    for r in conn.execute(
        """SELECT b.event_id, b.bookmaker, b.market, b.point, b.outcome, b.price, b.stake
           FROM paper_bets b LEFT JOIN effective_settlements s ON s.bet_id = b.bet_id
           WHERE s.bet_id IS NULL AND b.kind = 'ev'"""
    ).fetchall():
        key = (r["event_id"], r["bookmaker"], r["market"], r["point"], r["outcome"], r["price"])
        logged[key] = logged.get(key, Decimal(0)) + Decimal(r["stake"])
    exposure = open_exposure(conn)
    held = {(k[0], k[2], k[3], k[4]) for k, v in logged.items() if v > 0}
    """Selections (event, market, point, outcome) already holding open stake."""
    new: list[int] = []
    out: list[EvOpportunity] = list(bets)
    for i, b in enumerate(bets):
        key = (b.event.event_id, b.bookmaker, b.market, b.point, b.outcome, str(b.price))
        if b.suspect:
            # Logged with stake 0 by log_scan: never consumes fixture room.
            if b.sizing.stake != 0:
                out[i] = replace(b, sizing=replace(b.sizing, stake=Decimal(0)))
            continue
        selection = (b.event.event_id, b.market, b.point, b.outcome)
        if key not in logged and selection in held:
            # One open position per selection: a re-flag at a new price or book
            # must not stack another full stake on the same outcome.
            out[i] = replace(
                b, sizing=replace(b.sizing, stake=Decimal(0), reason="already holding selection")
            )
            continue
        if key in logged:
            if logged[key] != b.sizing.stake:
                out[i] = replace(
                    b, sizing=replace(b.sizing, stake=logged[key], reason="already logged")
                )
        else:
            new.append(i)
    capped = apply_fixture_cap(
        [(bets[i].event.event_id, bets[i].sizing.stake) for i in new],
        open_exposure=exposure,
        settings=settings,
    )
    # Global cap on total open +EV stake across all fixtures (EV order).
    total_room = Decimal(str(settings.max_open_fraction)) * settings.bankroll - sum(
        exposure.values(), Decimal(0)
    )
    for k, stake in enumerate(capped):
        allowed = floor_to_step(min(stake, max(total_room, Decimal(0))), settings.stake_step)
        if allowed < settings.min_bet:
            allowed = Decimal(0)
        total_room -= allowed
        capped[k] = allowed
    for i, stake in zip(new, capped, strict=True):
        b = bets[i]
        if stake == b.sizing.stake:
            continue
        reason = (
            "dropped by exposure cap"
            if stake == 0
            else f"shrunk by exposure cap from {b.sizing.stake}"
        )
        out[i] = replace(b, sizing=replace(b.sizing, stake=stake, reason=reason))
    return out


def current_bankroll(conn: sqlite3.Connection, start: Decimal) -> Decimal:
    """Paper bankroll for sizing: starting bankroll plus settled P&L."""
    row = conn.execute("SELECT pnl FROM effective_settlements").fetchall()
    return start + sum((Decimal(r["pnl"]) for r in row), Decimal(0))


def breaker_state(
    conn: sqlite3.Connection, settings: ArbForgeSettings, start: Decimal
) -> CircuitBreaker:
    """Replay settled P&L (corrections applied) through the circuit breaker,
    one step per settlement time: `settle` books a whole batch (e.g. every
    leg of an arb) at one timestamp, and a dip that exists only halfway
    through a batch must not trip the breaker (review 4 #1)."""
    breaker = CircuitBreaker.from_settings(settings, start)
    running = start
    for r in conn.execute(
        """SELECT settled_at, GROUP_CONCAT(pnl, ' ') AS pnls
           FROM effective_settlements GROUP BY settled_at ORDER BY settled_at"""
    ).fetchall():
        running += sum((Decimal(p) for p in r["pnls"].split()), Decimal(0))
        breaker.update(from_iso(r["settled_at"]), running)
    return breaker


def drawdown_halt(
    conn: sqlite3.Connection, settings: ArbForgeSettings, *, start: Decimal, now: datetime
) -> str | None:
    """The halt reason at `now`, or None."""
    return breaker_state(conn, settings, start).reason(now)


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
    "breaker_state",
    "current_bankroll",
    "drawdown_halt",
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

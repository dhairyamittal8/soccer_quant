"""The append-only paper ledger (CLAUDE.md hard rule 2).

Lifecycle of a flagged bet:

1. `log_scan`: every flagged arb leg and +EV bet becomes a `paper_bets` row
   with a UTC timestamp, book, price, stake, fair probability, and reason.
   Flags that don't get a stake (below the min bet, or an arb dead after
   rounding) are still logged with stake 0, so their CLV is tracked.
   Re-flagging the same price is de-duplicated.
2. `capture_closing_lines`: once kickoff has passed, the same book's last
   price fetched before kickoff becomes the closing line. If a sharp book
   quoted the market then, the de-vigged sharp probability at close is
   recorded too.
3. `settle_bets`: once a final score is in `results`, the result and P&L
   are written as a separate row.

CLV uses the same definition as `pricing.clv.ClosingLineValue.clv`:
`price / closing_price - 1`.
"""

from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.db import from_iso, to_iso
from soccer_quant.arbforge.fetcher.normalize import DRAW
from soccer_quant.arbforge.scanner import ScanResult, group_by_market, load_books, sharp_consensus
from soccer_quant.arbforge.scanner.books import effective_price
from soccer_quant.risk.metrics import maximum_drawdown

_ZERO = Decimal("0")
CLOSING_WINDOW = timedelta(hours=6)
"""A closing line must have been fetched within this window before kickoff.
An older price isn't a closing line; that bet is reported as missing a close."""


@dataclass(frozen=True, slots=True)
class LogReport:
    new_bets: int
    duplicates: int


def _insert_bet(
    conn: sqlite3.Connection,
    *,
    now: datetime,
    kind: str,
    group_id: str,
    event_id: str,
    bookmaker: str,
    market: str,
    outcome: str,
    point: str,
    price: Decimal,
    stake: Decimal,
    fair_probability: float,
    expected_value: float,
    source: str,
    trusted: bool,
    reason: str,
) -> bool:
    dup = conn.execute(
        """SELECT 1 FROM paper_bets WHERE kind=? AND group_id=? AND bookmaker=? AND outcome=?
           LIMIT 1""",
        (kind, group_id, bookmaker, outcome),
    ).fetchone()
    if dup:
        return False
    # OR IGNORE + the unique index make this idempotent even when two
    # processes pass the check above at once (review 4 #3).
    cur = conn.execute(
        """INSERT OR IGNORE INTO paper_bets (flagged_at, kind, group_id, event_id, bookmaker,
           market, outcome, point, price, stake, fair_probability, expected_value,
           probability_source, trusted, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            to_iso(now),
            kind,
            group_id,
            event_id,
            bookmaker,
            market,
            outcome,
            point,
            str(price),
            str(stake),
            fair_probability,
            expected_value,
            source,
            int(trusted),
            reason,
        ),
    )
    return cur.rowcount == 1


def log_scan(conn: sqlite3.Connection, result: ScanResult, *, ev_trusted: bool) -> LogReport:
    """Write every flagged opportunity in `result` to the ledger.

    `ev_trusted` is whether the +EV method has passed its backtest gate
    (CLAUDE.md rule 3). Arbs are trusted only if they survive rounding.
    """
    new = dup = 0
    now = result.scanned_at
    with conn:
        for arb in result.arbs:
            sig = "|".join(
                f"{leg.outcome}@{leg.bookmaker}:{leg.price_book.price_of(leg.outcome)}"
                for leg in arb.legs
            )
            group_id = f"arb:{arb.event.event_id}:{arb.market}:{arb.point}:{sig}"
            total_inverse = sum(Decimal(1) / p for p in arb.sizing.prices)
            for leg, stake in zip(arb.legs, arb.sizing.stakes, strict=True):
                price = leg.price_book.price_of(leg.outcome)
                inserted = _insert_bet(
                    conn,
                    now=now,
                    kind="arb",
                    group_id=group_id,
                    event_id=arb.event.event_id,
                    bookmaker=leg.bookmaker,
                    market=arb.market,
                    outcome=leg.outcome,
                    point=arb.point,
                    price=price,
                    stake=stake if arb.sizing.alive and not arb.suspect else _ZERO,
                    fair_probability=float((Decimal(1) / price) / total_inverse),
                    expected_value=arb.margin,
                    source="arb",
                    trusted=arb.sizing.alive and not arb.suspect,
                    reason=f"arb margin {arb.margin:.4%}; {arb.sizing.reason}"
                    + (
                        f"; SUSPECT palpable error on {', '.join(arb.suspect)} (likely voided)"
                        if arb.suspect
                        else ""
                    ),
                )
                new, dup = (new + 1, dup) if inserted else (new, dup + 1)
        for i, bet in enumerate(result.ev_bets):
            tag = result.steam.get(i)
            steam = (
                ""
                if tag is None
                else f"; sharp moved {tag.move.delta:+.1%}"
                + (" (stale soft line)" if tag.stale else "")
            )
            group_id = (
                f"ev:{bet.event.event_id}:{bet.market}:{bet.point}:{bet.bookmaker}:"
                f"{bet.outcome}:{bet.price}"
            )
            inserted = _insert_bet(
                conn,
                now=now,
                kind="ev",
                group_id=group_id,
                event_id=bet.event.event_id,
                bookmaker=bet.bookmaker,
                market=bet.market,
                outcome=bet.outcome,
                point=bet.point,
                price=bet.price,
                stake=_ZERO if bet.suspect else bet.sizing.stake,
                fair_probability=bet.fair_probability,
                expected_value=bet.expected_value,
                source=bet.consensus_source,
                trusted=ev_trusted and not bet.suspect,
                reason=f"EV {bet.expected_value:.2%} vs {bet.consensus_source}; "
                f"{bet.sizing.reason}{steam}"
                + ("; SUSPECT implausible EV (stale/erroneous price)" if bet.suspect else ""),
            )
            new, dup = (new + 1, dup) if inserted else (new, dup + 1)
    return LogReport(new_bets=new, duplicates=dup)


@dataclass(frozen=True, slots=True)
class ClosingReport:
    captured: int
    missing: int


def capture_closing_lines(
    conn: sqlite3.Connection, settings: ArbForgeSettings, *, now: datetime
) -> ClosingReport:
    """Record closing lines for bets whose event has kicked off. Bets with no
    quote inside `CLOSING_WINDOW` before kickoff are counted as `missing`
    and retried on the next call. A later fetch can't fill them in, because
    only quotes fetched before kickoff are considered."""
    pending = conn.execute(
        """SELECT b.bet_id, b.event_id, b.bookmaker, b.market, b.outcome, b.point,
                  e.commence_time
           FROM paper_bets b JOIN events e ON e.event_id = b.event_id
           LEFT JOIN bet_closing_lines c ON c.bet_id = b.bet_id
           WHERE c.bet_id IS NULL AND e.commence_time <= ?""",
        (to_iso(now),),
    ).fetchall()
    captured = missing = 0
    sharp_cache: dict[tuple[str, str, str], dict[str, float] | None] = {}
    with conn:
        for b in pending:
            kickoff = from_iso(b["commence_time"])
            row = conn.execute(
                """SELECT q.price FROM quotes q
                   JOIN quote_observations o ON o.quote_id = q.quote_id
                   WHERE q.event_id=? AND q.bookmaker=? AND q.market=? AND q.outcome=?
                     AND q.point=? AND o.fetched_at < ? AND o.fetched_at >= ?
                   ORDER BY o.fetched_at DESC, q.book_last_update DESC, q.quote_id DESC LIMIT 1""",
                (
                    b["event_id"],
                    b["bookmaker"],
                    b["market"],
                    b["outcome"],
                    b["point"],
                    to_iso(kickoff),
                    to_iso(kickoff - CLOSING_WINDOW),
                ),
            ).fetchone()
            if row is None:
                missing += 1
                continue
            key = (b["event_id"], b["market"], b["point"])
            if key not in sharp_cache:
                sharp_cache[key] = _sharp_fair_at(conn, settings, key, kickoff)
            fair_map = sharp_cache[key]
            conn.execute(
                "INSERT INTO bet_closing_lines VALUES (?,?,?,?)",
                (
                    b["bet_id"],
                    # Same basis as the logged price: net of exchange commission.
                    str(
                        effective_price(Decimal(row["price"]), b["bookmaker"], settings.commissions)
                    ),
                    None if fair_map is None else fair_map.get(b["outcome"]),
                    to_iso(now),
                ),
            )
            captured += 1
    return ClosingReport(captured=captured, missing=missing)


def _sharp_fair_at(
    conn: sqlite3.Connection,
    settings: ArbForgeSettings,
    key: tuple[str, str, str],
    kickoff: datetime,
) -> dict[str, float] | None:
    just_before = kickoff - timedelta(microseconds=1)
    books = load_books(
        conn,
        now=just_before,
        max_quote_age=CLOSING_WINDOW,
        as_of=just_before,
        commissions=settings.commissions,
    )
    group = group_by_market(books).get(key)
    if not group:
        return None
    consensus = sharp_consensus(group, settings)
    if consensus is None:
        return None
    return dict(zip(group[0].outcomes, consensus.probabilities, strict=True))


def bet_result(
    market: str, outcome: str, point: str, home: str, away: str, home_goals: int, away_goals: int
) -> str | None:
    """'win', 'loss', 'push' or 'void' for one bet, given the final score.

    None when an h2h outcome matches neither team nor Draw: the bet stays
    unsettled (and `doctor` flags it) instead of being booked as a loss."""
    if market == "h2h":
        if outcome not in (home, away, DRAW):
            return None
        winner = home if home_goals > away_goals else away if away_goals > home_goals else DRAW
        return "win" if outcome == winner else "loss"
    if market == "btts" and outcome in ("Yes", "No"):
        both = home_goals > 0 and away_goals > 0
        return "win" if both == (outcome == "Yes") else "loss"
    if market == "totals" and point and (Decimal(point) * 2) % 1 != 0:
        return "void"  # quarter line: never flagged by the scanner; refuse to guess
    if market == "totals" and point:
        line = Decimal(point)
        total = Decimal(home_goals + away_goals)
        if total == line:
            return "push"
        over = total > line
        if outcome == "Over":
            return "win" if over else "loss"
        if outcome == "Under":
            return "loss" if over else "win"
    return "void"


def settle_bets(conn: sqlite3.Connection, *, now: datetime) -> int:
    rows = conn.execute(
        """SELECT b.bet_id, b.market, b.outcome, b.point, b.price, b.stake,
                  e.home_team, e.away_team, r.home_score, r.away_score
           FROM paper_bets b
           JOIN events e ON e.event_id = b.event_id
           JOIN results r ON r.event_id = b.event_id
           LEFT JOIN effective_settlements s ON s.bet_id = b.bet_id
           WHERE s.bet_id IS NULL"""
    ).fetchall()
    skipped = 0
    with conn:
        for r in rows:
            result = bet_result(
                r["market"],
                r["outcome"],
                r["point"],
                r["home_team"],
                r["away_team"],
                r["home_score"],
                r["away_score"],
            )
            if result is None:
                skipped += 1  # outcome name no longer matches the event: never guess
                continue
            stake, price = Decimal(r["stake"]), Decimal(r["price"])
            pnl = stake * (price - 1) if result == "win" else -stake if result == "loss" else _ZERO
            cur = conn.execute(  # OR IGNORE: a concurrent settle already booked it
                "INSERT OR IGNORE INTO bet_settlements VALUES (?,?,?,?)",
                (r["bet_id"], result, str(pnl), to_iso(now)),
            )
            skipped += 1 - cur.rowcount
    return len(rows) - skipped


RESULTS = ("win", "loss", "push", "void")


def correct_settlement(
    conn: sqlite3.Connection, bet_id: int, result: str, *, reason: str, now: datetime
) -> Decimal:
    """Supersede a bet's settlement with a new correction row (CLAUDE.md rule
    2: nothing is edited or deleted). P&L is recomputed from the logged stake
    and price. Returns the corrected P&L."""
    if result not in RESULTS:
        raise ValueError(f"result must be one of {RESULTS}")
    if not reason.strip():
        raise ValueError("a correction needs a reason")
    row = conn.execute(
        """SELECT b.stake, b.price, s.result FROM paper_bets b
           JOIN effective_settlements s ON s.bet_id = b.bet_id WHERE b.bet_id = ?""",
        (bet_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"bet {bet_id} has no settlement to correct (settle it first)")
    if row["result"] == result:
        raise ValueError(f"bet {bet_id} is already settled as {result}")
    stake, price = Decimal(row["stake"]), Decimal(row["price"])
    pnl = stake * (price - 1) if result == "win" else -stake if result == "loss" else _ZERO
    with conn:
        conn.execute(
            """INSERT INTO bet_settlement_corrections (bet_id, result, pnl, reason, corrected_at)
               VALUES (?,?,?,?,?)""",
            (bet_id, result, str(pnl), reason.strip(), to_iso(now)),
        )
    return pnl


@dataclass(frozen=True, slots=True)
class LedgerSummary:
    flagged: int
    staked_bets: int
    settled_staked: int
    open_staked: int
    total_staked: Decimal
    pnl: Decimal
    roi: float | None
    bankroll: Decimal
    max_drawdown: float
    clv_count: int
    avg_clv: float | None
    clv_beat_rate: float | None
    missing_closing: int
    equity_curve: tuple[tuple[str, Decimal], ...]
    sharp_clv_count: int = 0
    avg_sharp_clv: float | None = None
    """Mean EV at the sharp no-vig close: `p_close * price - 1`. The same CLV
    definition the backtest gate uses, so live and backtest are comparable."""


def summarize(
    conn: sqlite3.Connection, *, starting_bankroll: Decimal, trusted_only: bool = False
) -> LedgerSummary:
    """Paper P&L, ROI, drawdown and CLV over the ledger.

    ROI = P&L / total staked on settled bets. CLV is over every flagged bet
    with a closing line, staked or not, because CLV judges the signal, not
    the sizing.
    """
    where = "WHERE b.trusted = 1" if trusted_only else ""
    rows = conn.execute(
        f"""SELECT b.bet_id, b.price, b.stake, e.commence_time, c.closing_price,
                   c.closing_fair_probability, s.pnl, s.settled_at
            FROM paper_bets b
            JOIN events e ON e.event_id = b.event_id
            LEFT JOIN bet_closing_lines c ON c.bet_id = b.bet_id
            LEFT JOIN effective_settlements s ON s.bet_id = b.bet_id
            {where}
            ORDER BY COALESCE(s.settled_at, ''), b.bet_id"""
    ).fetchall()
    staked = [r for r in rows if Decimal(r["stake"]) > 0]
    settled = [r for r in staked if r["pnl"] is not None]
    total_staked = sum((Decimal(r["stake"]) for r in settled), _ZERO)
    pnl = sum((Decimal(r["pnl"]) for r in settled), _ZERO)
    curve: list[tuple[str, Decimal]] = [("start", starting_bankroll)]
    bank = starting_bankroll
    for r in settled:
        bank += Decimal(r["pnl"])
        curve.append((r["settled_at"], bank))
    clvs = [
        float(Decimal(r["price"]) / Decimal(r["closing_price"]) - 1)
        for r in rows
        if r["closing_price"] is not None
    ]
    kicked_off_without_close = sum(
        1 for r in rows if r["closing_price"] is None and r["pnl"] is not None
    )
    sharp = [
        float(r["closing_fair_probability"]) * float(r["price"]) - 1.0
        for r in rows
        if r["closing_fair_probability"] is not None
    ]
    return LedgerSummary(
        sharp_clv_count=len(sharp),
        avg_sharp_clv=sum(sharp) / len(sharp) if sharp else None,
        flagged=len(rows),
        staked_bets=len(staked),
        settled_staked=len(settled),
        open_staked=len(staked) - len(settled),
        total_staked=total_staked,
        pnl=pnl,
        roi=float(pnl / total_staked) if total_staked > 0 else None,
        bankroll=bank,
        max_drawdown=maximum_drawdown([max(v, _ZERO) for _, v in curve]),
        clv_count=len(clvs),
        avg_clv=sum(clvs) / len(clvs) if clvs else None,
        clv_beat_rate=sum(c > 0 for c in clvs) / len(clvs) if clvs else None,
        missing_closing=kicked_off_without_close,
        equity_curve=tuple(curve),
    )


@dataclass(frozen=True, slots=True)
class SegmentStats:
    segment: str
    flagged: int
    staked_bets: int
    settled: int
    total_staked: Decimal
    pnl: Decimal
    roi: float | None
    clv_count: int
    avg_clv: float | None


def _segments(kind: str, source: str, reason: str, book: str) -> list[str]:
    out = [f"kind:{kind}", f"book:{book}"]
    if kind == "ev":
        out.append(f"source:{source.split('(')[0]}")
        if "stale soft line" in reason:
            out.append("steam:stale")
        elif "sharp moved" in reason:
            out.append("steam:moved")
        else:
            out.append("steam:none")
    return out


def attribution(conn: sqlite3.Connection) -> list[SegmentStats]:
    """Ledger performance per segment (kind, consensus source, steam tag), so
    you can see which kind of flag actually makes money and beats the close."""
    rows = conn.execute(
        """SELECT b.kind, b.probability_source, b.reason, b.bookmaker, b.price, b.stake,
                  c.closing_price, s.pnl
           FROM paper_bets b
           LEFT JOIN bet_closing_lines c ON c.bet_id = b.bet_id
           LEFT JOIN effective_settlements s ON s.bet_id = b.bet_id"""
    ).fetchall()
    acc: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        for seg in _segments(r["kind"], r["probability_source"], r["reason"], r["bookmaker"]):
            acc.setdefault(seg, []).append(r)
    out: list[SegmentStats] = []
    for seg, members in sorted(acc.items()):
        staked = [r for r in members if Decimal(r["stake"]) > 0]
        settled = [r for r in staked if r["pnl"] is not None]
        total = sum((Decimal(r["stake"]) for r in settled), _ZERO)
        pnl = sum((Decimal(r["pnl"]) for r in settled), _ZERO)
        clvs = [
            float(Decimal(r["price"]) / Decimal(r["closing_price"]) - 1)
            for r in members
            if r["closing_price"] is not None
        ]
        out.append(
            SegmentStats(
                segment=seg,
                flagged=len(members),
                staked_bets=len(staked),
                settled=len(settled),
                total_staked=total,
                pnl=pnl,
                roi=float(pnl / total) if total > 0 else None,
                clv_count=len(clvs),
                avg_clv=sum(clvs) / len(clvs) if clvs else None,
            )
        )
    return out


EXPORT_COLUMNS = (
    "bet_id",
    "flagged_at",
    "kind",
    "group_id",
    "sport_key",
    "commence_time",
    "home_team",
    "away_team",
    "bookmaker",
    "market",
    "point",
    "outcome",
    "price",
    "stake",
    "fair_probability",
    "expected_value",
    "probability_source",
    "trusted",
    "reason",
    "closing_price",
    "closing_fair_probability",
    "clv",
    "result",
    "pnl",
    "settled_at",
    "original_result",
    "corrected_at",
    "correction_reason",
)


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _cell(value: object) -> object:
    """CSV-injection guard: API-supplied text (team names) that a spreadsheet
    would run as a formula gets a leading `'`. Numbers, including negative
    P&L and CLV, are left alone."""
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        try:
            Decimal(value)
        except ArithmeticError:
            return "'" + value
    return value


def export_csv(conn: sqlite3.Connection, path: Path) -> int:
    """Write the full ledger (flag + closing line + settlement, one row per
    bet) to CSV for outside analysis. Returns the row count."""
    rows = conn.execute(
        """SELECT b.bet_id, b.flagged_at, b.kind, b.group_id, e.sport_key, e.commence_time,
                  e.home_team, e.away_team, b.bookmaker, b.market, b.point, b.outcome, b.price,
                  b.stake, b.fair_probability, b.expected_value, b.probability_source,
                  b.trusted, b.reason, c.closing_price, c.closing_fair_probability,
                  s.result, s.pnl, s.settled_at, s.original_result, s.corrected_at,
                  s.correction_reason
           FROM paper_bets b JOIN events e ON e.event_id = b.event_id
           LEFT JOIN bet_closing_lines c ON c.bet_id = b.bet_id
           LEFT JOIN effective_settlements s ON s.bet_id = b.bet_id
           ORDER BY b.bet_id"""
    ).fetchall()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=EXPORT_COLUMNS)
        writer.writeheader()
        for r in rows:
            record = {k: r[k] for k in r.keys()}  # noqa: SIM118 - sqlite3.Row
            record["clv"] = (
                ""
                if r["closing_price"] is None
                else f"{Decimal(r['price']) / Decimal(r['closing_price']) - 1:.6f}"
            )
            writer.writerow({k: _cell(record.get(k)) for k in EXPORT_COLUMNS})
    return len(rows)


__all__ = [
    "CLOSING_WINDOW",
    "EXPORT_COLUMNS",
    "ClosingReport",
    "LedgerSummary",
    "LogReport",
    "SegmentStats",
    "attribution",
    "bet_result",
    "capture_closing_lines",
    "export_csv",
    "log_scan",
    "settle_bets",
    "summarize",
]

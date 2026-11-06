from __future__ import annotations

import sqlite3
from datetime import timedelta

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.paper import log_scan
from soccer_quant.arbforge.scanner import scan, sharp_moves

from .helpers import NOW, add_book, add_event, h2h

S = ArbForgeSettings()


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = db.connect(":memory:")
    add_event(c)
    return c


def seed_steam(conn: sqlite3.Connection, *, soft_reacted: bool) -> None:
    # Pinnacle: Away shortens from 3.75 to 3.10 (sharp money on Away).
    add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"), at=NOW - timedelta(minutes=90))
    add_book(conn, "pinnacle", h2h("2.25", "3.55", "3.10"), at=NOW - timedelta(minutes=5))
    if soft_reacted:
        add_book(conn, "fanduel", h2h("2.20", "3.40", "3.40"), at=NOW - timedelta(minutes=2))
    else:
        # fanduel still shows the pre-move Away price, last updated before the move.
        add_book(
            conn,
            "fanduel",
            h2h("2.05", "3.40", "3.80"),
            at=NOW - timedelta(minutes=2),
            book_update=NOW - timedelta(minutes=80),
        )


def test_sharp_move_detected(conn: sqlite3.Connection) -> None:
    seed_steam(conn, soft_reacted=False)
    moves = sharp_moves(conn, now=NOW, sharp_books=("pinnacle",))
    away = [m for m in moves if m.outcome == "Away"]
    assert len(away) == 1
    assert away[0].delta > 0.02
    assert away[0].moved_at == NOW - timedelta(minutes=5)
    home = [m for m in moves if m.outcome == "Home"]
    assert home
    assert home[0].delta < 0


def test_stale_soft_line_is_tagged_and_logged(conn: sqlite3.Connection) -> None:
    seed_steam(conn, soft_reacted=False)
    # The stale fanduel book update is 80 min old: allow it through freshness.
    settings = S.model_copy(update={"max_quote_age_minutes": 120})
    result = scan(conn, settings, now=NOW)
    away = [i for i, b in enumerate(result.ev_bets) if b.outcome == "Away"]
    assert away
    tag = result.steam[away[0]]
    assert tag.stale
    log_scan(conn, result, ev_trusted=False)
    reason = conn.execute(
        "SELECT reason FROM paper_bets WHERE outcome='Away' AND kind='ev'"
    ).fetchone()["reason"]
    assert "sharp moved" in reason
    assert "stale soft line" in reason


def test_reacted_soft_book_is_not_stale(conn: sqlite3.Connection) -> None:
    seed_steam(conn, soft_reacted=True)
    result = scan(conn, S, now=NOW)
    for i in result.steam:
        assert not result.steam[i].stale


def test_small_moves_and_no_sharp_books(conn: sqlite3.Connection) -> None:
    add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"), at=NOW - timedelta(minutes=60))
    add_book(conn, "pinnacle", h2h("2.07", "3.55", "3.78"), at=NOW - timedelta(minutes=5))
    assert sharp_moves(conn, now=NOW, sharp_books=("pinnacle",)) == []
    assert sharp_moves(conn, now=NOW, sharp_books=()) == []


def test_single_snapshot_unknown_market_and_btts(conn: sqlite3.Connection) -> None:
    add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"), at=NOW - timedelta(minutes=5))
    for at, home in ((50, "1.80"), (5, "1.50")):
        add_book(
            conn,
            "pinnacle",
            {"Home": home, "Away": "2.0"},
            market="spreads",
            point="-1",
            at=NOW - timedelta(minutes=at),
        )
    assert sharp_moves(conn, now=NOW, sharp_books=("pinnacle",)) == []
    for at, yes, no in ((50, "1.80", "2.00"), (5, "1.50", "2.60")):
        add_book(
            conn, "pinnacle", {"Yes": yes, "No": no}, market="btts", at=NOW - timedelta(minutes=at)
        )
    moves = sharp_moves(conn, now=NOW, sharp_books=("pinnacle",))
    assert {(m.market, m.outcome) for m in moves} == {("btts", "Yes"), ("btts", "No")}


def test_later_small_tick_does_not_reset_move_time(conn: sqlite3.Connection) -> None:
    """Review #6: a soft book that repriced after the real move is not 'stale'
    just because the sharp book ticked slightly afterwards."""
    move = NOW - timedelta(minutes=80)
    add_book(conn, "pinnacle", h2h("2.40", "3.40", "3.10"), at=NOW - timedelta(minutes=110))
    add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"), at=move)  # the real move
    add_book(conn, "pinnacle", h2h("2.07", "3.55", "3.78"), at=NOW - timedelta(minutes=5))  # tick
    add_book(
        conn,
        "fanduel",
        h2h("2.25", "3.40", "3.50"),
        at=NOW - timedelta(minutes=2),
        book_update=NOW - timedelta(minutes=50),
    )  # repriced after the move
    moves = [
        m for m in sharp_moves(conn, now=NOW, sharp_books=("pinnacle",)) if m.outcome == "Home"
    ]
    assert moves[0].moved_at == move
    settings = S.model_copy(update={"max_quote_age_minutes": 120})
    result = scan(conn, settings, now=NOW)
    home = [i for i, b in enumerate(result.ev_bets) if b.outcome == "Home"]
    assert home
    assert not result.steam[home[0]].stale

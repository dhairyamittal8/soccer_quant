"""Backtest-only Nautilus replay of the ArbForge paper ledger (ADR-0016)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.__main__ import main as arbforge_main
from soccer_quant.arbforge.paper import summarize
from soccer_quant.integrations.nautilus.betting import (
    LedgerBet,
    betting_instrument,
    load_ledger_bets,
    replay,
)

T0 = datetime(2026, 10, 1, 12, tzinfo=UTC)


def seed(conn: sqlite3.Connection) -> None:
    """Five staked bets (win, loss, push, open, 3-dp price) plus one zero-stake flag."""
    events = [("e1", "A", "B", 2, 0), ("e2", "C", "D", 1, 2), ("e3", "E", "F", 1, 1)]
    for i, (eid, h, a, hg, ag) in enumerate(events):
        ko = T0 + timedelta(days=i + 1)
        conn.execute(
            "INSERT INTO events VALUES (?,?,?,?,?)", (eid, "soccer_epl", db.to_iso(ko), h, a)
        )
        conn.execute("INSERT INTO results VALUES (?,?,?,?)", (eid, hg, ag, db.to_iso(ko)))
    conn.execute(
        "INSERT INTO events VALUES ('e4','soccer_epl',?,'G','H')",
        (db.to_iso(T0 + timedelta(days=9)),),
    )
    bets = [
        # (event, market, point, outcome, price, stake, result)
        ("e1", "h2h", "", "A", "2.30", "4.00", "win"),
        ("e2", "h2h", "", "C", "1.909", "5.00", "loss"),
        ("e3", "totals", "2", "Over", "1.95", "3.50", "push"),
        ("e4", "h2h", "", "G", "3.10", "2.00", None),
        ("e1", "h2h", "", "B", "4.20", "0", "loss"),
    ]
    for n, (eid, market, point, outcome, price, stake, result) in enumerate(bets, start=1):
        conn.execute(
            """INSERT INTO paper_bets (flagged_at, kind, group_id, event_id, bookmaker, market,
               outcome, point, price, stake, fair_probability, expected_value,
               probability_source, trusted, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                db.to_iso(T0 + timedelta(hours=n)),
                "ev",
                f"g{n}",
                eid,
                "fanduel",
                market,
                outcome,
                point,
                price,
                stake,
                0.5,
                0.05,
                "sharp:pinnacle",
                1,
                "test",
            ),
        )
        if result:
            s, p = Decimal(stake), Decimal(price)
            pnl = s * (p - 1) if result == "win" else -s if result == "loss" else Decimal(0)
            conn.execute(
                "INSERT INTO bet_settlements VALUES (?,?,?,?)",
                (n, result, str(pnl), db.to_iso(T0 + timedelta(days=5))),
            )
    conn.commit()


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = db.connect(":memory:")
    seed(c)
    return c


def test_load_only_staked_bets_in_flag_order(conn: sqlite3.Connection) -> None:
    bets = load_ledger_bets(conn)
    assert [b.bet_id for b in bets] == [1, 2, 3, 4]
    assert bets[3].result is None


def test_replay_fills_every_bet_and_matches_ledger_pnl(conn: sqlite3.Connection) -> None:
    bets = load_ledger_bets(conn)
    report = replay(bets, starting_balance=Decimal(100))
    assert report.consistent
    assert [f.bet_id for f in report.fills] == [1, 2, 3, 4]
    assert all(f.side == "BACK" for f in report.fills)
    assert {f.bet_id: f.price for f in report.fills}[2] == Decimal("1.909")
    assert report.settled == 3
    expected = Decimal("4.00") * Decimal("1.30") - Decimal("5.00")
    assert report.pnl == expected
    assert report.pnl == summarize(conn, starting_bankroll=Decimal(100)).pnl


def test_empty_ledger() -> None:
    report = replay([], starting_balance=Decimal(100))
    assert report.fills == []
    assert report.consistent


def test_instrument_identity_is_deterministic(conn: sqlite3.Connection) -> None:
    bet = load_ledger_bets(conn)[2]
    a = betting_instrument(bet, price_precision=3)
    b = betting_instrument(bet, price_precision=3)
    assert a.id == b.id
    assert a.id.venue.value == "ARBFORGE"
    assert a.selection_handicap == 2.0
    other = betting_instrument(load_ledger_bets(conn)[0], price_precision=3)
    assert other.id != a.id


def test_mismatch_is_reported() -> None:
    """A bet whose stake has more precision than Nautilus quantities (2 dp)
    can't fill exactly and must be reported, not silently rounded."""
    bet = LedgerBet(
        bet_id=1,
        event_id="x",
        event_name="X v Y",
        kickoff=T0 + timedelta(days=1),
        market="h2h",
        point="",
        outcome="X",
        flagged_at=T0,
        price=Decimal("2.00"),
        stake=Decimal("1.005"),
        result=None,
    )
    report = replay([bet], starting_balance=Decimal(100))
    assert report.unfilled == [1]
    assert not report.consistent


def test_cli_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "af.sqlite3"
    c = db.connect(path)
    seed(c)
    c.close()
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(path))
    assert arbforge_main(["verify"]) == 0
    out = capsys.readouterr().out
    assert "fills=4/4" in out
    assert "MATCH" in out


def test_hashed_id_collision_is_refused(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from soccer_quant.integrations.nautilus import betting

    monkeypatch.setattr(betting, "_int_id", lambda *_: 7)  # force every id to collide
    bets = [b for b in load_ledger_bets(conn) if b.stake > 0]
    with pytest.raises(ValueError, match="id collision"):
        replay(bets, starting_balance=Decimal(100))


def test_replay_matches_ledger_after_a_correction(conn: sqlite3.Connection) -> None:
    from soccer_quant.arbforge.paper import correct_settlement

    correct_settlement(conn, 1, "void", reason="match annulled", now=T0 + timedelta(days=6))
    nt = replay(load_ledger_bets(conn), starting_balance=Decimal(100))
    ledger = summarize(conn, starting_bankroll=Decimal(100))
    assert nt.consistent
    assert nt.pnl == ledger.pnl

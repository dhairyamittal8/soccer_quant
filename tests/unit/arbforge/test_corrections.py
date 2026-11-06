"""Settlement corrections are new rows (CLAUDE.md rule 2; backlog #34)."""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.paper import correct_settlement, settle_bets, summarize

from .helpers import NOW, add_event


def ledger_with_one_settled_bet() -> sqlite3.Connection:
    conn = db.connect(":memory:")
    add_event(conn)
    conn.execute(
        """INSERT INTO paper_bets (flagged_at, kind, group_id, event_id, bookmaker, market,
           outcome, point, price, stake, fair_probability, expected_value,
           probability_source, trusted, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            db.to_iso(NOW),
            "ev",
            "g1",
            "e1",
            "fanduel",
            "h2h",
            "Home",
            "",
            "2.50",
            "4.00",
            0.45,
            0.12,
            "sharp:pinnacle",
            1,
            "test",
        ),
    )
    # Reported after extra time as a home win; the 90-minute result was a draw.
    conn.execute("INSERT INTO results VALUES ('e1', 2, 1, ?)", (db.to_iso(NOW),))
    conn.commit()
    assert settle_bets(conn, now=NOW) == 1
    return conn


def test_correction_supersedes_without_editing() -> None:
    conn = ledger_with_one_settled_bet()
    assert summarize(conn, starting_bankroll=Decimal(100)).pnl == Decimal("6.0000")
    pnl = correct_settlement(conn, 1, "loss", reason="1X2 settles on 90 min: 1-1", now=NOW)
    assert pnl == Decimal("-4.00")
    s = summarize(conn, starting_bankroll=Decimal(100))
    assert s.pnl == Decimal("-4.00")
    original = conn.execute("SELECT result, pnl FROM bet_settlements").fetchone()
    assert (original["result"], original["pnl"]) == ("win", "6.0000")  # untouched
    view = conn.execute("SELECT result, corrected_at FROM effective_settlements").fetchone()
    assert view["result"] == "loss"
    assert view["corrected_at"] is not None
    # A later correction wins over an earlier one.
    correct_settlement(conn, 1, "void", reason="match annulled", now=NOW)
    assert summarize(conn, starting_bankroll=Decimal(100)).pnl == Decimal(0)
    assert settle_bets(conn, now=NOW) == 0  # never re-settled


def test_export_shows_corrections(tmp_path: Path) -> None:
    import csv

    from soccer_quant.arbforge.paper import export_csv

    conn = ledger_with_one_settled_bet()
    correct_settlement(conn, 1, "loss", reason="90 min was 1-1", now=NOW)
    export_csv(conn, tmp_path / "l.csv")
    (row,) = csv.DictReader((tmp_path / "l.csv").open())
    assert (row["result"], row["original_result"]) == ("loss", "win")
    assert row["correction_reason"] == "90 min was 1-1"
    assert row["corrected_at"]


def test_corrections_are_append_only_and_validated() -> None:
    conn = ledger_with_one_settled_bet()
    with pytest.raises(ValueError, match="reason"):
        correct_settlement(conn, 1, "loss", reason="  ", now=NOW)
    with pytest.raises(ValueError, match="already settled"):
        correct_settlement(conn, 1, "win", reason="x", now=NOW)
    with pytest.raises(ValueError, match="no settlement"):
        correct_settlement(conn, 99, "loss", reason="x", now=NOW)
    with pytest.raises(ValueError, match="result"):
        correct_settlement(conn, 1, "half", reason="x", now=NOW)
    correct_settlement(conn, 1, "loss", reason="x", now=NOW)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE bet_settlement_corrections SET result = 'win'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM bet_settlement_corrections")


def test_cli_correct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from soccer_quant.arbforge.__main__ import main

    path = tmp_path / "af.sqlite3"
    mem = ledger_with_one_settled_bet()
    mem.backup(disk := sqlite3.connect(path))
    disk.close()
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(path))
    with pytest.raises(SystemExit):
        main(["correct", "--bet-id", "1", "--result", "loss"])  # no reason
    capsys.readouterr()
    assert main(["correct", "--bet-id", "1", "--result", "loss", "--reason", "90 min"]) == 0
    assert "original kept" in capsys.readouterr().out
    assert main(["correct", "--bet-id", "1", "--result", "loss", "--reason", "again"]) == 1

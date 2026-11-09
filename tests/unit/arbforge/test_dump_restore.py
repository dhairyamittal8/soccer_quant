"""Ledger as SQL text for scheduled cloud runs (dump/restore)."""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.paper import correct_settlement, summarize

from .helpers import NOW
from .test_corrections import ledger_with_one_settled_bet


def test_round_trip_keeps_rows_triggers_and_view(tmp_path: Path) -> None:
    conn = ledger_with_one_settled_bet()
    correct_settlement(conn, 1, "loss", reason="90 min", now=NOW)
    sql = db.dump_sql(conn)
    target = tmp_path / "restored.sqlite3"
    db.restore_sql(target, sql)
    back = db.connect(target)
    assert summarize(back, starting_bankroll=Decimal(100)).pnl == Decimal("-4.00")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        back.execute("DELETE FROM paper_bets")
    assert db.dump_sql(back).count("INSERT INTO") == sql.count("INSERT INTO")
    # The next insert continues the id sequence.
    nxt = back.execute(
        "INSERT INTO bet_settlement_corrections (bet_id, result, pnl, reason, corrected_at) "
        "VALUES (1,'void','0','x',?)",
        (db.to_iso(NOW),),
    ).lastrowid
    assert nxt == 2


def test_restore_never_overwrites(tmp_path: Path) -> None:
    target = tmp_path / "af.sqlite3"
    db.connect(target).close()
    with pytest.raises(FileExistsError):
        db.restore_sql(target, "SELECT 1;")


def test_cli_dump_and_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from soccer_quant.arbforge.__main__ import main

    src = tmp_path / "a.sqlite3"
    db.connect(src).close()
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(src))
    assert main(["dump", "--file", str(tmp_path / "l.sql")]) == 0
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "b.sqlite3"))
    assert main(["restore", "--file", str(tmp_path / "l.sql")]) == 0
    assert (tmp_path / "b.sqlite3").exists()

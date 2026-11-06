from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.__main__ import EV_METHOD_NAME, gate_passed, main

from .helpers import add_book, add_event, h2h


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "af.sqlite3"
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(path))
    return path


def test_gate_passed_uses_latest_result(db_path: Path) -> None:
    conn = db.connect(db_path)
    assert not gate_passed(conn, EV_METHOD_NAME)
    conn.execute(
        "INSERT INTO model_gate_results (evaluated_at, model_name, passed, report_json) "
        "VALUES ('2026-01-01T00:00:00+00:00', ?, 1, '{}')",
        (EV_METHOD_NAME,),
    )
    assert gate_passed(conn, EV_METHOD_NAME)
    conn.execute(
        "INSERT INTO model_gate_results (evaluated_at, model_name, passed, report_json) "
        "VALUES ('2026-02-01T00:00:00+00:00', ?, 0, '{}')",
        (EV_METHOD_NAME,),
    )
    assert not gate_passed(conn, EV_METHOD_NAME)


def test_scan_close_settle_summary(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    now = db.utc_now()
    kickoff = now + timedelta(days=1)
    conn = db.connect(db_path)
    add_event(conn, kickoff=kickoff)
    at = now - timedelta(minutes=2)
    add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"), at=at)
    add_book(conn, "draftkings", h2h("2.30", "3.30", "3.20"), at=at)
    add_book(conn, "fanduel", h2h("2.00", "4.20", "4.40"), at=at)
    add_book(conn, "betmgm", {"Home": "2.30", "Draw": "3.30", "Away": "3.20"}, market="h2h", at=at)
    add_book(
        conn, "fanduel", {"Over": "2.10", "Under": "1.95"}, market="totals", point="2.5", at=at
    )
    add_book(conn, "betmgm", {"Over": "1.80", "Under": "2.12"}, market="totals", point="2.5", at=at)
    conn.commit()
    conn.close()

    assert main(["scan"]) == 0
    out = capsys.readouterr().out
    assert "ARB" in out
    assert "EV " in out
    assert "ev_trusted=False" in out

    for cmd in ("close", "settle", "summary", "export"):
        assert main([cmd]) == 0
    out = capsys.readouterr().out
    assert "closing lines captured=0" in out
    assert "settled=0" in out
    assert "gate consensus_ev: NOT PASSED" in out
    assert "exported" in out
    assert (db_path.parent / "exports" / "ledger.csv").exists()

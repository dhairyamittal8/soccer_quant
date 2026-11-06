from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.__main__ import main
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.paper import log_scan
from soccer_quant.arbforge.report import build_report, clv_drift, write_report
from soccer_quant.arbforge.scanner import scan

from .helpers import NOW, add_book, add_event, h2h

S = ArbForgeSettings()


def add_bets_with_clv(conn: sqlite3.Connection, clvs: list[float]) -> None:
    add_event(conn)
    for n, clv in enumerate(clvs, start=1):
        price = 2.0 * (1 + clv)
        conn.execute(
            """INSERT INTO paper_bets (flagged_at, kind, group_id, event_id, bookmaker, market,
               outcome, point, price, stake, fair_probability, expected_value,
               probability_source, trusted, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                db.to_iso(NOW + timedelta(minutes=n)),
                "ev",
                f"g{n}",
                "e1",
                "fd",
                "h2h",
                "Home",
                "",
                f"{price:.4f}",
                "1",
                0.5,
                0.05,
                "sharp:pinnacle",
                0,
                "t",
            ),
        )
        conn.execute(
            "INSERT INTO bet_closing_lines VALUES (?,?,?,?)", (n, "2.0000", None, db.to_iso(NOW))
        )


class TestDrift:
    def test_no_data(self) -> None:
        d = clv_drift(db.connect(":memory:"))
        assert d.n == 0
        assert not d.alert

    def test_small_sample_never_alerts(self) -> None:
        conn = db.connect(":memory:")
        add_bets_with_clv(conn, [-0.05] * 10)
        d = clv_drift(conn, window=50)
        assert not d.alert
        assert "only 10" in d.message

    def test_recent_turn_negative_alerts(self) -> None:
        conn = db.connect(":memory:")
        add_bets_with_clv(conn, [0.05] * 100 + [-0.02] * 20)
        d = clv_drift(conn, window=20)
        assert d.all_time is not None
        assert d.all_time > 0
        assert d.recent == pytest.approx(-0.02, abs=1e-4)
        assert d.alert
        assert "turned negative" in d.message

    def test_healthy(self) -> None:
        conn = db.connect(":memory:")
        add_bets_with_clv(conn, [0.02] * 60)
        d = clv_drift(conn, window=50)
        assert not d.alert
        assert d.message.startswith("ok")


def test_report_contents(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "x.sqlite3")
    add_event(conn)
    add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
    add_book(conn, "draftkings", h2h("2.30", "3.30", "3.20"))
    add_book(conn, "fanduel", h2h("2.00", "4.20", "4.40"))
    log_scan(conn, scan(conn, S, now=NOW), ev_trusted=False)
    text = build_report(conn, S, now=NOW)
    assert text.startswith("# ArbForge paper report: 2026-11-06")
    assert "Paper trading only" in text
    assert "Small sample" in text
    assert "No strategy has passed the trust gate" in text
    assert "| kind:arb |" in text
    assert "Flags today (" in text
    path = write_report(conn, S, now=NOW, out_dir=tmp_path / "reports")
    assert path.name == "2026-11-06.md"
    assert path.read_text() == text


def test_cli_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
    assert main(["report"]) == 0
    out = capsys.readouterr().out
    assert "wrote" in out
    assert (tmp_path / "reports").is_dir()


def test_markdown_cells_escape_api_text() -> None:
    from soccer_quant.arbforge.report import _md

    assert _md("A|B <script>") == "A\\|B &lt;script&gt;"
    assert _md("Plain FC") == "Plain FC"
    assert _md("[x](http://e.example)") == "\\[x\\](http://e.example)"
    assert _md("`code`") == "\\`code\\`"

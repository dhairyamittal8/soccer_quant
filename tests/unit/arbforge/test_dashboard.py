from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.backtest import GateResult, record_gate
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.dashboard import build_state, make_server
from soccer_quant.arbforge.paper import log_scan
from soccer_quant.arbforge.scanner import scan

from .helpers import NOW, add_book, add_event, h2h


def seed(path: Path | str) -> ArbForgeSettings:
    settings = ArbForgeSettings(db_path=Path(str(path)))
    conn = db.connect(path)
    add_event(conn)
    add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
    add_book(conn, "draftkings", h2h("2.30", "3.30", "3.20"))
    add_book(conn, "fanduel", h2h("2.00", "4.20", "4.40"))
    add_book(conn, "betmgm", h2h("2.60", "3.40", "3.50"))
    conn.execute(
        "UPDATE api_fetches SET credits_remaining = 420 "
        "WHERE fetch_id = (SELECT MAX(fetch_id) FROM api_fetches)"
    )
    log_scan(conn, scan(conn, settings, now=NOW), ev_trusted=False)
    record_gate(
        conn,
        GateResult(
            "consensus_ev",
            False,
            {"enough_bets": False, "positive_clv": True},
            {"log_loss": 1.0, "betting": {"n_bets": 12, "roi": 0.05, "avg_clv": 0.01}},
        ),
        now=NOW - timedelta(days=1),
    )
    conn.commit()
    conn.close()
    return settings


class TestState:
    def test_state_contents(self, tmp_path: Path) -> None:
        settings = seed(tmp_path / "af.sqlite3")
        conn = db.connect(settings.db_path)
        before = conn.execute("SELECT COUNT(*) FROM paper_bets").fetchone()[0]
        state = build_state(conn, settings, now=NOW)
        # Viewing never writes to the ledger.
        assert conn.execute("SELECT COUNT(*) FROM paper_bets").fetchone()[0] == before
        assert state["paper_only"] is True
        assert state["ev_trusted"] is False
        assert state["halt"] is None
        names = {c["name"]: c["status"] for c in state["readiness"]}
        assert names["db schema"] == "ok"
        assert "history csvs" not in names  # skipped on every refresh
        assert all(not c["name"].startswith("network") for c in state["readiness"])
        assert state["feed"]["credits_remaining"] == 420
        assert state["arbs"]
        assert state["ev_bets"]
        assert all(leg["stake"] <= 5.0 for a in state["arbs"] for leg in a["legs"])
        ev0 = state["ev_bets"][0]
        assert ev0["american"].startswith(("+", "-"))
        assert all(leg["american"] for a in state["arbs"] for leg in a["legs"])
        assert state["recent_bets"][0]["american"]
        assert state["ledger"]["flagged"] == before
        assert state["ledger"]["equity_curve"] == [["start", 100.0]]
        (gate,) = state["gates"]
        assert gate["model"] == "consensus_ev"
        assert gate["failed_checks"] == ["enough_bets"]
        assert gate["n_bets"] == 12
        assert len(state["recent_bets"]) == before
        assert state["reliability"] == []  # nothing settled in this seed
        kinds = {f["kind"] for f in state["plan"]}
        assert "closing" in kinds  # the seeded event kicks off tomorrow
        assert state["plan_budget"] == 420 - settings.min_credits_reserve
        assert state["clv_hist"] == []
        json.dumps(state)  # serializable

    def test_empty_database(self, tmp_path: Path) -> None:
        settings = ArbForgeSettings(db_path=tmp_path / "empty.sqlite3")
        conn = db.connect(settings.db_path)
        state = build_state(conn, settings, now=NOW)
        assert state["feed"]["last_fetch_at"] is None
        assert state["arbs"] == []
        assert state["gates"] == []


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    settings = seed(tmp_path / "af.sqlite3")
    srv = make_server(settings, port=0, clock=lambda: NOW)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_address[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        srv.shutdown()
        srv.server_close()


class TestServer:
    def test_page_and_state(self, server: str) -> None:
        with urllib.request.urlopen(server + "/") as resp:
            html = resp.read().decode()
            assert resp.headers["Content-Type"].startswith("text/html")
            assert "default-src 'none'" in resp.headers["Content-Security-Policy"]
        assert "<title>ArbForge Paper Desk</title>" in html
        assert "Paper trading only" in html
        with urllib.request.urlopen(server + "/api/state") as resp:
            state = json.loads(resp.read())
        assert state["paper_only"] is True
        assert state["arbs"]

    def test_unknown_path_404(self, server: str) -> None:
        with pytest.raises(urllib.error.HTTPError) as info:
            urllib.request.urlopen(server + "/nope")
        assert info.value.code == 404

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
    def test_write_methods_refused(self, server: str, method: str) -> None:
        req = urllib.request.Request(server + "/api/state", method=method, data=b"{}")
        with pytest.raises(urllib.error.HTTPError) as info:
            urllib.request.urlopen(req)
        assert info.value.code == 405

    @pytest.mark.parametrize("host", ["attacker.example", "attacker.example:{port}", ""])
    def test_dns_rebinding_host_refused(self, server: str, host: str) -> None:
        port = server.rsplit(":", 1)[1]
        for path in ("/", "/api/state"):
            req = urllib.request.Request(server + path)
            req.add_unredirected_header("Host", host.format(port=port))
            with pytest.raises(urllib.error.HTTPError) as info:
                urllib.request.urlopen(req)
            assert info.value.code == 403

    def test_localhost_host_allowed(self, server: str) -> None:
        port = server.rsplit(":", 1)[1]
        req = urllib.request.Request(server + "/api/state")
        req.add_unredirected_header("Host", f"localhost:{port}")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200

    def test_refuses_non_loopback_host(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="loopback"):
            make_server(ArbForgeSettings(db_path=tmp_path / "x.sqlite3"), host="0.0.0.0")


def test_reliability_and_clv_histogram(tmp_path: Path) -> None:
    from soccer_quant.arbforge.dashboard.state import clv_histogram, reliability

    conn = db.connect(tmp_path / "r.sqlite3")
    add_event(conn)
    for n, (p, price, close, result) in enumerate(
        [
            (0.45, "2.30", "2.20", "win"),
            (0.42, "2.40", "2.50", "loss"),
            (0.25, "4.20", "4.00", "loss"),
        ],
        start=1,
    ):
        conn.execute(
            """INSERT INTO paper_bets (flagged_at, kind, group_id, event_id, bookmaker, market,
               outcome, point, price, stake, fair_probability, expected_value,
               probability_source, trusted, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                db.to_iso(NOW),
                "ev",
                f"g{n}",
                "e1",
                "fd",
                "h2h",
                "Home",
                "",
                price,
                "1",
                p,
                0.05,
                "s",
                1,
                "t",
            ),
        )
        conn.execute(
            "INSERT INTO bet_closing_lines VALUES (?,?,?,?)", (n, close, None, db.to_iso(NOW))
        )
        conn.execute(
            "INSERT INTO bet_settlements VALUES (?,?,?,?)", (n, result, "0", db.to_iso(NOW))
        )
    rel = reliability(conn)
    assert sum(b["n"] for b in rel) == 3
    forty = next(b for b in rel if b["lower"] == pytest.approx(0.4))
    assert forty["n"] == 2
    assert forty["rate"] == 0.5
    hist = clv_histogram(conn)
    assert sum(b["n"] for b in hist) == 3
    assert sum(b["n"] for b in hist if b["lower"] >= 0) == 2  # two bets beat the close

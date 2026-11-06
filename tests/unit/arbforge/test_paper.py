from __future__ import annotations

import sqlite3
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.paper import (
    bet_result,
    capture_closing_lines,
    log_scan,
    settle_bets,
    summarize,
)
from soccer_quant.arbforge.scanner import scan

from .helpers import KICKOFF, NOW, add_book, add_event, h2h

S = ArbForgeSettings()


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = db.connect(":memory:")
    add_event(c)
    return c


def seed_opportunities(conn: sqlite3.Connection) -> None:
    add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
    add_book(conn, "draftkings", h2h("2.30", "3.30", "3.20"))
    add_book(conn, "fanduel", h2h("2.00", "4.20", "4.40"))
    add_book(conn, "betmgm", h2h("2.60", "3.40", "3.50"))


class TestBetResult:
    @pytest.mark.parametrize(
        ("market", "outcome", "point", "hg", "ag", "expected"),
        [
            ("h2h", "Home", "", 2, 1, "win"),
            ("h2h", "Draw", "", 1, 1, "win"),
            ("h2h", "Away", "", 1, 1, "loss"),
            ("totals", "Over", "2.5", 2, 1, "win"),
            ("totals", "Under", "2.5", 2, 1, "loss"),
            ("totals", "Under", "3", 2, 1, "push"),
            ("totals", "Over", "2.25", 2, 0, "void"),
            ("btts", "Yes", "", 1, 1, "win"),
            ("btts", "No", "", 1, 1, "loss"),
            ("btts", "No", "", 2, 0, "win"),
            ("btts", "Maybe", "", 2, 0, "void"),
            ("spreads", "Home", "-1", 2, 0, "void"),
        ],
    )
    def test_results(
        self, market: str, outcome: str, point: str, hg: int, ag: int, expected: str
    ) -> None:
        assert bet_result(market, outcome, point, "Home", "Away", hg, ag) == expected


class TestLifecycle:
    def test_full_paper_lifecycle(self, conn: sqlite3.Connection) -> None:
        seed_opportunities(conn)
        result = scan(conn, S, now=NOW)
        report = log_scan(conn, result, ev_trusted=False)
        assert report.new_bets > 0

        # Re-logging the same scan doesn't duplicate anything.
        again = log_scan(conn, scan(conn, S, now=NOW + timedelta(minutes=1)), ev_trusted=False)
        assert again.new_bets == 0
        assert again.duplicates == report.new_bets

        bets = conn.execute("SELECT * FROM paper_bets").fetchall()
        assert {b["kind"] for b in bets} == {"arb", "ev"}
        assert all(b["flagged_at"].endswith("+00:00") for b in bets)
        assert all(b["trusted"] == 0 for b in bets if b["kind"] == "ev")
        assert all(Decimal(b["stake"]) <= S.max_stake for b in bets)

        # Before kickoff: no closing lines yet.
        assert capture_closing_lines(conn, S, now=NOW).captured == 0

        # Closing prices fetched 5 min before kickoff.
        close_at = KICKOFF - timedelta(minutes=5)
        add_book(conn, "pinnacle", h2h("2.20", "3.50", "3.50"), at=close_at)
        add_book(conn, "draftkings", h2h("2.20", "3.30", "3.30"), at=close_at)
        add_book(conn, "fanduel", h2h("2.00", "3.90", "4.00"), at=close_at)
        add_book(conn, "betmgm", h2h("2.40", "3.40", "3.40"), at=close_at)
        # A price fetched after kickoff must not become the closing line.
        add_book(conn, "betmgm", h2h("9.00", "9.00", "9.00"), at=KICKOFF + timedelta(minutes=1))

        after = KICKOFF + timedelta(minutes=10)
        closing = capture_closing_lines(conn, S, now=after)
        assert closing.captured == len(bets)
        assert closing.missing == 0
        assert capture_closing_lines(conn, S, now=after).captured == 0
        mgm = conn.execute(
            """SELECT c.closing_price, c.closing_fair_probability FROM bet_closing_lines c
               JOIN paper_bets b USING (bet_id) WHERE b.bookmaker='betmgm' AND b.outcome='Home'"""
        ).fetchone()
        assert mgm["closing_price"] == "2.40"
        assert mgm["closing_fair_probability"] is not None

        conn.execute(
            "INSERT INTO results VALUES ('e1', 2, 0, ?)",
            (db.to_iso(KICKOFF + timedelta(hours=2)),),
        )
        settled = settle_bets(conn, now=KICKOFF + timedelta(hours=3))
        assert settled == len(bets)
        assert settle_bets(conn, now=KICKOFF + timedelta(hours=4)) == 0

        summary = summarize(conn, starting_bankroll=S.bankroll)
        assert summary.flagged == len(bets)
        assert summary.clv_count == len(bets)
        assert summary.missing_closing == 0
        assert summary.open_staked == 0
        expected_pnl = Decimal(0)
        for b in bets:
            stake, price = Decimal(b["stake"]), Decimal(b["price"])
            expected_pnl += stake * (price - 1) if b["outcome"] == "Home" else -stake
        assert summary.pnl == expected_pnl
        assert summary.bankroll == S.bankroll + expected_pnl
        assert summary.equity_curve[0] == ("start", S.bankroll)
        assert 0.0 <= summary.max_drawdown <= 1.0
        # betmgm Home 2.60 closed 2.40: CLV positive for that bet.
        assert summary.avg_clv is not None
        # Sharp CLV uses the Pinnacle no-vig close (recorded for every bet here).
        assert summary.sharp_clv_count == len(bets)
        fair = {
            r["bet_id"]: r["closing_fair_probability"]
            for r in conn.execute("SELECT bet_id, closing_fair_probability FROM bet_closing_lines")
        }
        expected = sum(fair[b["bet_id"]] * float(b["price"]) - 1 for b in bets) / len(bets)
        assert summary.avg_sharp_clv == pytest.approx(expected)

    def test_missing_closing_line_is_reported(self, conn: sqlite3.Connection) -> None:
        seed_opportunities(conn)
        log_scan(conn, scan(conn, S, now=NOW), ev_trusted=True)
        # Only stale quotes exist (from NOW-5min, a day before kickoff): outside the window.
        closing = capture_closing_lines(conn, S, now=KICKOFF + timedelta(minutes=1))
        assert closing.captured == 0
        assert closing.missing > 0

    def test_trusted_only_summary_and_empty_ledger(self, conn: sqlite3.Connection) -> None:
        empty = summarize(conn, starting_bankroll=S.bankroll)
        assert empty.flagged == 0
        assert empty.roi is None
        assert empty.avg_clv is None
        assert empty.max_drawdown == 0.0
        seed_opportunities(conn)
        log_scan(conn, scan(conn, S, now=NOW), ev_trusted=False)
        trusted = summarize(conn, starting_bankroll=S.bankroll, trusted_only=True)
        assert trusted.flagged == sum(
            1
            for r in conn.execute("SELECT trusted FROM paper_bets").fetchall()
            if r["trusted"] == 1
        )


def test_attribution_segments(conn: sqlite3.Connection) -> None:
    from soccer_quant.arbforge.paper import attribution

    seed_opportunities(conn)
    log_scan(conn, scan(conn, S, now=NOW), ev_trusted=False)
    close_at = KICKOFF - timedelta(minutes=5)
    for book in ("pinnacle", "draftkings", "fanduel", "betmgm"):
        add_book(conn, book, h2h("2.20", "3.50", "3.50"), at=close_at)
    capture_closing_lines(conn, S, now=KICKOFF + timedelta(minutes=1))
    conn.execute("INSERT INTO results VALUES ('e1', 1, 0, ?)", (db.to_iso(KICKOFF),))
    settle_bets(conn, now=KICKOFF + timedelta(hours=3))
    segs = {s.segment: s for s in attribution(conn)}
    assert {"kind:arb", "kind:ev", "source:sharp:pinnacle", "steam:none", "book:fanduel"} <= set(
        segs
    )
    total = segs["kind:arb"].flagged + segs["kind:ev"].flagged
    assert total == conn.execute("SELECT COUNT(*) FROM paper_bets").fetchone()[0]
    ev = segs["kind:ev"]
    assert ev.clv_count == ev.flagged
    assert ev.pnl == sum(
        (
            Decimal(r["pnl"])
            for r in conn.execute(
                "SELECT s.pnl FROM paper_bets b JOIN bet_settlements s USING (bet_id) "
                "WHERE b.kind='ev'"
            )
        ),
        Decimal(0),
    )


def test_export_csv(conn: sqlite3.Connection, tmp_path: Path) -> None:
    import csv

    from soccer_quant.arbforge.paper import EXPORT_COLUMNS, export_csv

    seed_opportunities(conn)
    log_scan(conn, scan(conn, S, now=NOW), ev_trusted=False)
    close_at = KICKOFF - timedelta(minutes=5)
    for book in ("pinnacle", "draftkings", "fanduel", "betmgm"):
        add_book(conn, book, h2h("2.20", "3.50", "3.50"), at=close_at)
    capture_closing_lines(conn, S, now=KICKOFF + timedelta(minutes=1))
    n = export_csv(conn, tmp_path / "out" / "ledger.csv")
    with (tmp_path / "out" / "ledger.csv").open() as fh:
        rows = list(csv.DictReader(fh))
    assert n == len(rows) > 0
    assert tuple(rows[0]) == EXPORT_COLUMNS
    assert all(r["clv"] for r in rows)
    assert all(r["result"] == "" for r in rows)  # not settled yet


def test_export_cells_neutralise_formulas_but_keep_numbers() -> None:
    from soccer_quant.arbforge.paper import _cell

    assert _cell('=HYPERLINK("x")') == '\'=HYPERLINK("x")'
    assert _cell("@SUM(A1)") == "'@SUM(A1)"
    assert _cell("+cmd") == "'+cmd"
    assert _cell("-0.050000") == "-0.050000"
    assert _cell("Arsenal") == "Arsenal"
    assert _cell(None) == ""
    assert _cell(2.5) == 2.5


def test_unrecognised_h2h_outcome_is_left_unsettled() -> None:
    """Review 3 #1: an outcome matching neither team nor Draw isn't a loss."""
    from soccer_quant.arbforge.paper import bet_result

    assert bet_result("h2h", "Man Utd", "", "Manchester United", "Chelsea", 2, 0) is None
    assert bet_result("h2h", "Draw", "", "Manchester United", "Chelsea", 1, 1) == "win"

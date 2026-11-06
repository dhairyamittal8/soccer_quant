from __future__ import annotations

import sqlite3
from datetime import timedelta
from decimal import Decimal

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.scanner import (
    find_arbs,
    find_ev_bets,
    load_books,
    median_consensus,
    scan,
    shin_devig,
)

from .helpers import NOW, add_book, add_event, add_fetch, h2h

S = ArbForgeSettings()


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = db.connect(":memory:")
    add_event(c)
    return c


def books(conn: sqlite3.Connection) -> list:  # type: ignore[type-arg]
    return load_books(conn, now=NOW, max_quote_age=timedelta(minutes=30))


class TestLoadBooks:
    def test_incomplete_h2h_book_is_excluded(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "draftkings", {"Home": "2.5", "Away": "2.9"})
        assert books(conn) == []

    def test_stale_quotes_are_excluded(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "draftkings", h2h("2.1", "3.5", "3.6"), at=NOW - timedelta(hours=2))
        assert books(conn) == []

    def test_started_events_are_excluded(self, conn: sqlite3.Connection) -> None:
        add_event(conn, "live", kickoff=NOW - timedelta(minutes=1))
        add_book(conn, "draftkings", h2h("2.1", "3.5", "3.6"), eid="live")
        assert books(conn) == []

    def test_latest_quote_wins(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "draftkings", h2h("2.1", "3.5", "3.6"), at=NOW - timedelta(minutes=20))
        add_book(conn, "draftkings", h2h("2.2", "3.4", "3.5"), at=NOW - timedelta(minutes=2))
        (book,) = books(conn)
        assert book.prices == (Decimal("2.2"), Decimal("3.4"), Decimal("3.5"))
        assert book.outcomes == ("Home", "Draw", "Away")

    def test_mismatched_book_update_times_are_excluded(self, conn: sqlite3.Connection) -> None:
        fid = add_fetch(conn, NOW - timedelta(minutes=1))
        for outcome, price, upd in [
            ("Home", "2.1", NOW - timedelta(minutes=1)),
            ("Draw", "3.5", NOW - timedelta(hours=3)),
            ("Away", "3.6", NOW - timedelta(minutes=1)),
        ]:
            conn.execute(
                """INSERT INTO quotes (fetch_id, event_id, bookmaker, market, outcome, point,
                   price, book_last_update, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    fid,
                    "e1",
                    "fanduel",
                    "h2h",
                    outcome,
                    "",
                    price,
                    db.to_iso(upd),
                    db.to_iso(NOW - timedelta(minutes=1)),
                ),
            )
        assert books(conn) == []

    def test_totals_only_pair_same_point_and_unknown_markets_skipped(
        self, conn: sqlite3.Connection
    ) -> None:
        add_book(conn, "draftkings", {"Over": "1.9"}, market="totals", point="2.5")
        add_book(conn, "draftkings", {"Under": "1.9"}, market="totals", point="3.5")
        add_book(conn, "draftkings", {"Yes": "1.8"}, market="btts")  # one-sided: incomplete
        add_book(conn, "draftkings", {"Home": "1.9", "Away": "1.9"}, market="spreads", point="-1")
        assert books(conn) == []

    def test_btts_books_and_arb(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "draftkings", {"Yes": "2.10", "No": "1.75"}, market="btts")
        add_book(conn, "fanduel", {"Yes": "1.80", "No": "2.10"}, market="btts")
        bs = books(conn)
        assert {b.outcomes for b in bs} == {("Yes", "No")}
        (arb,) = find_arbs(bs, S)
        assert [(leg.outcome, leg.bookmaker) for leg in arb.legs] == [
            ("Yes", "draftkings"),
            ("No", "fanduel"),
        ]


class TestArbs:
    def test_cross_book_three_way_arb(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "draftkings", h2h("2.30", "3.30", "3.20"))
        add_book(conn, "fanduel", h2h("2.00", "4.20", "3.10"))
        add_book(conn, "betmgm", h2h("2.10", "3.40", "4.00"))
        (arb,) = find_arbs(books(conn), S)
        assert [(leg.outcome, leg.bookmaker) for leg in arb.legs] == [
            ("Home", "draftkings"),
            ("Draw", "fanduel"),
            ("Away", "betmgm"),
        ]
        expected_sum = 1 / 2.30 + 1 / 4.20 + 1 / 4.00
        assert arb.sizing.implied_sum == pytest.approx(expected_sum)
        assert arb.margin == pytest.approx(1 / expected_sum - 1)
        assert arb.sizing.alive

    def test_sharp_book_is_never_an_arb_leg(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "draftkings", h2h("2.30", "3.30", "3.20"))
        add_book(conn, "pinnacle", h2h("2.00", "9.00", "9.00"))
        assert find_arbs(books(conn), S) == []

    def test_normal_vig_market_is_not_an_arb(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "draftkings", h2h("2.10", "3.50", "3.60"))
        add_book(conn, "fanduel", h2h("2.05", "3.40", "4.00"))
        assert find_arbs(books(conn), S) == []

    def test_below_min_margin_is_ignored(self, conn: sqlite3.Connection) -> None:
        add_book(
            conn, "draftkings", {"Over": "2.01", "Under": "1.80"}, market="totals", point="2.5"
        )
        add_book(conn, "fanduel", {"Over": "1.80", "Under": "2.00"}, market="totals", point="2.5")
        # S = 1/2.01 + 1/2.00 = 0.9975 -> margin 0.25% < 0.5% threshold
        assert find_arbs(books(conn), S) == []
        loose = ArbForgeSettings(min_arb_margin=0.0)
        assert len(find_arbs(books(conn), loose)) == 1


class TestEv:
    def test_ev_against_sharp_consensus(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
        add_book(conn, "fanduel", h2h("2.05", "3.40", "4.40"))
        bets = find_ev_bets(books(conn), S)
        assert [(b.bookmaker, b.outcome) for b in bets] == [("fanduel", "Away")]
        bet = bets[0]
        fair = shin_devig((Decimal("2.08"), Decimal("3.55"), Decimal("3.75")))[2]
        assert bet.fair_probability == pytest.approx(fair)
        assert bet.expected_value == pytest.approx(fair * 4.40 - 1)
        assert bet.consensus_source == "sharp:pinnacle"
        # ~13% EV on a long shot: quarter Kelly is $0.98 on $100, under the
        # $1 min bet. Flagged but zero-staked, with the reason kept.
        assert bet.sizing.stake == 0
        assert "min bet" in bet.sizing.reason

    def test_bigger_edge_gets_a_capped_stake(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
        add_book(conn, "fanduel", h2h("2.60", "3.40", "3.50"))
        (bet,) = find_ev_bets(books(conn), S)
        assert bet.outcome == "Home"
        assert 0 < bet.sizing.stake <= S.max_stake

    def test_fallback_median_consensus_is_leave_one_out(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "draftkings", h2h("2.10", "3.50", "3.60"))
        add_book(conn, "fanduel", h2h("2.12", "3.45", "3.55"))
        add_book(conn, "betmgm", h2h("2.08", "3.55", "3.65"))
        add_book(conn, "betrivers", h2h("2.10", "3.50", "4.60"))
        bets = find_ev_bets(books(conn), S)
        assert [(b.bookmaker, b.outcome) for b in bets] == [("betrivers", "Away")]
        assert bets[0].consensus_source == "consensus:median(3)"

    def test_too_few_books_for_fallback(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "draftkings", h2h("2.10", "3.50", "3.60"))
        add_book(conn, "fanduel", h2h("2.10", "3.50", "5.00"))
        assert find_ev_bets(books(conn), S) == []

    def test_median_consensus_sums_to_one(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "draftkings", h2h("2.10", "3.50", "3.60"))
        add_book(conn, "fanduel", h2h("2.12", "3.45", "3.55"))
        c = median_consensus(books(conn), 2)
        assert c is not None
        assert sum(c.probabilities) == pytest.approx(1.0)

    def test_shin_falls_back_on_zero_margin_book(self) -> None:
        probs = shin_devig((Decimal("2.0"), Decimal("2.0")))
        assert probs == pytest.approx((0.5, 0.5))


def test_scan_end_to_end(conn: sqlite3.Connection) -> None:
    add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
    add_book(conn, "draftkings", h2h("2.30", "3.30", "3.20"))
    add_book(conn, "fanduel", h2h("2.00", "4.20", "4.40"))
    result = scan(conn, S, now=NOW)
    assert result.books == 3
    assert result.markets == 1
    assert result.arbs
    assert result.ev_bets


class TestFixtureExposure:
    def test_two_ev_bets_on_one_fixture_are_capped(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
        add_book(conn, "fanduel", h2h("2.60", "3.40", "3.50"))
        add_book(conn, "betmgm", h2h("2.10", "3.40", "4.80"))
        uncapped = scan(conn, ArbForgeSettings(max_fixture_fraction=1.0), now=NOW)
        assert not any(b.suspect for b in uncapped.ev_bets)
        total = sum(b.sizing.stake for b in uncapped.ev_bets)
        assert total > Decimal("4")  # the scenario genuinely exceeds a $4 cap
        capped = scan(conn, ArbForgeSettings(max_fixture_fraction=0.04), now=NOW)
        assert sum(b.sizing.stake for b in capped.ev_bets) <= Decimal("4")
        assert capped.ev_bets[0].sizing.stake == uncapped.ev_bets[0].sizing.stake  # best EV first
        assert any("exposure cap" in b.sizing.reason for b in capped.ev_bets)

    def test_logged_bet_is_not_double_counted(self, conn: sqlite3.Connection) -> None:
        from soccer_quant.arbforge.paper import log_scan
        from soccer_quant.arbforge.scanner import open_exposure

        add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
        add_book(conn, "fanduel", h2h("2.60", "3.40", "3.50"))
        first = scan(conn, S, now=NOW)
        log_scan(conn, first, ev_trusted=False)
        assert open_exposure(conn)["e1"] == first.ev_bets[0].sizing.stake
        again = scan(conn, S, now=NOW + timedelta(minutes=1))
        assert again.ev_bets[0].sizing.stake == first.ev_bets[0].sizing.stake


class TestExchangeCommission:
    def settings(self) -> ArbForgeSettings:
        return ArbForgeSettings(bettable_books=("draftkings", "betfair_ex_uk"), min_arb_margin=0.0)

    def test_commission_kills_a_fake_arb(self, conn: sqlite3.Connection) -> None:
        # Raw 2.02 / 2.02: S = 0.990, a 1% arb. Net of 5% commission the exchange leg
        # is 1.969, so S = 1.003: no arb.
        add_book(
            conn, "draftkings", {"Over": "2.02", "Under": "1.80"}, market="totals", point="2.5"
        )
        add_book(
            conn, "betfair_ex_uk", {"Over": "1.85", "Under": "2.02"}, market="totals", point="2.5"
        )
        no_comm = self.settings().model_copy(update={"commissions": {}})
        assert find_arbs(load_books(conn, now=NOW, max_quote_age=timedelta(minutes=30)), no_comm)
        books = load_books(
            conn,
            now=NOW,
            max_quote_age=timedelta(minutes=30),
            commissions=self.settings().commissions,
        )
        exchange = next(b for b in books if b.bookmaker == "betfair_ex_uk")
        assert exchange.price_of("Under") == Decimal("1.9690")
        assert find_arbs(books, self.settings()) == []
        assert scan(conn, self.settings(), now=NOW).arbs == ()

    def test_logged_and_closing_prices_are_net(self, conn: sqlite3.Connection) -> None:
        from soccer_quant.arbforge.paper import capture_closing_lines, log_scan

        from .helpers import KICKOFF

        settings = ArbForgeSettings(bettable_books=("betfair_ex_uk",), min_consensus_books=1)
        add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
        add_book(conn, "betfair_ex_uk", h2h("2.70", "3.40", "3.50"))
        result = scan(conn, settings, now=NOW)
        log_scan(conn, result, ev_trusted=False)
        logged = conn.execute(
            "SELECT price FROM paper_bets WHERE bookmaker='betfair_ex_uk'"
        ).fetchone()
        assert Decimal(logged["price"]) == Decimal("2.6150")  # 1 + 0.95 * 1.70
        add_book(
            conn, "betfair_ex_uk", h2h("2.70", "3.40", "3.50"), at=KICKOFF - timedelta(minutes=5)
        )
        capture_closing_lines(conn, settings, now=KICKOFF + timedelta(minutes=1))
        close = conn.execute("SELECT closing_price FROM bet_closing_lines").fetchone()
        assert Decimal(close["closing_price"]) == Decimal(logged["price"])  # same basis, CLV 0

    def test_invalid_commission(self) -> None:
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            ArbForgeSettings(commissions={"x": 1.5})


class TestPalpableGuard:
    def test_far_off_leg_marks_arb_suspect(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
        add_book(conn, "draftkings", h2h("2.10", "3.40", "3.60"))
        add_book(conn, "fanduel", h2h("2.05", "3.45", "3.70"))
        add_book(conn, "betmgm", h2h("2.10", "3.50", "9.00"))  # Away 9.00 vs ~3.7 everywhere
        (arb,) = scan(conn, S, now=NOW).arbs
        assert arb.suspect == ("Away",)

    def test_normal_arb_not_suspect(self, conn: sqlite3.Connection) -> None:
        add_book(conn, "draftkings", h2h("2.30", "3.30", "3.20"))
        add_book(conn, "fanduel", h2h("2.00", "4.20", "3.10"))
        add_book(conn, "betmgm", h2h("2.10", "3.40", "4.00"))
        (arb,) = scan(conn, S, now=NOW).arbs
        assert arb.suspect == ()

    def test_suspect_flags_logged_with_zero_stake(self, conn: sqlite3.Connection) -> None:
        from soccer_quant.arbforge.paper import log_scan

        add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
        add_book(conn, "draftkings", h2h("2.10", "3.40", "3.60"))
        add_book(conn, "fanduel", h2h("2.05", "3.45", "3.70"))
        add_book(conn, "betmgm", h2h("2.10", "3.50", "9.00"))
        result = scan(conn, S, now=NOW)
        implausible = [b for b in result.ev_bets if b.suspect]
        assert implausible  # Away @ 9.00 is EV > 25% vs Pinnacle
        log_scan(conn, result, ev_trusted=True)
        rows = conn.execute(
            "SELECT kind, stake, trusted, reason FROM paper_bets WHERE reason LIKE '%SUSPECT%'"
        ).fetchall()
        assert {r["kind"] for r in rows} == {"arb", "ev"}
        assert all(Decimal(r["stake"]) == 0 for r in rows)
        assert all(r["trusted"] == 0 for r in rows)


class TestReviewRegressions:
    def test_logged_zero_stake_does_not_free_room(self, conn: sqlite3.Connection) -> None:
        """Review #2: a bet logged at stake 0 (dropped by the cap) must not
        later be netted at its current stake, which would breach the cap."""
        from soccer_quant.arbforge.paper import log_scan
        from soccer_quant.arbforge.scanner import open_exposure

        settings = ArbForgeSettings(max_fixture_fraction=0.04)  # $4 per fixture
        add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
        add_book(conn, "fanduel", h2h("2.60", "3.40", "3.50"))
        add_book(conn, "betmgm", h2h("2.10", "3.40", "4.80"))
        log_scan(conn, scan(conn, settings, now=NOW), ev_trusted=False)
        assert open_exposure(conn)["e1"] <= Decimal("4")
        # A new +EV price appears on the same fixture.
        add_book(conn, "betrivers", h2h("2.10", "4.10", "3.50"), at=NOW - timedelta(minutes=1))
        log_scan(conn, scan(conn, settings, now=NOW + timedelta(minutes=1)), ev_trusted=False)
        assert open_exposure(conn)["e1"] <= Decimal("4")

    def test_suspect_bets_do_not_consume_room(self, conn: sqlite3.Connection) -> None:
        """Review #3."""
        settings = ArbForgeSettings(max_fixture_fraction=0.05)
        add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
        add_book(conn, "fanduel", h2h("2.60", "3.40", "3.50"))  # real edge on Home
        add_book(conn, "betmgm", h2h("2.10", "3.40", "9.00"))  # implausible Away
        result = scan(conn, settings, now=NOW)
        suspect = [b for b in result.ev_bets if b.suspect]
        real = [b for b in result.ev_bets if not b.suspect]
        assert suspect
        assert all(b.sizing.stake == 0 for b in suspect)
        assert real[0].sizing.stake > 0

    def test_sizing_uses_live_bankroll(self, conn: sqlite3.Connection) -> None:
        """Review #7: after a $40 settled loss, stakes are capped at 5% of $60."""
        from soccer_quant.arbforge.scanner import current_bankroll

        add_event(conn, "old", kickoff=NOW - timedelta(days=2))
        conn.execute(
            """INSERT INTO paper_bets (flagged_at, kind, group_id, event_id, bookmaker, market,
               outcome, point, price, stake, fair_probability, expected_value,
               probability_source, trusted, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                db.to_iso(NOW - timedelta(days=3)),
                "ev",
                "g",
                "old",
                "fd",
                "h2h",
                "Home",
                "",
                "2.0",
                "40",
                0.6,
                0.2,
                "s",
                1,
                "t",
            ),
        )
        conn.execute("INSERT INTO bet_settlements VALUES (1, 'loss', '-40', ?)", (db.to_iso(NOW),))
        assert current_bankroll(conn, Decimal(100)) == Decimal(60)
        add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
        add_book(conn, "fanduel", h2h("2.60", "3.40", "3.50"))
        result = scan(conn, S, now=NOW)
        assert result.ev_bets
        assert all(b.sizing.stake <= Decimal("3.00") for b in result.ev_bets)  # 5% of 60


def test_global_open_exposure_cap(conn: sqlite3.Connection) -> None:
    settings = ArbForgeSettings(max_open_fraction=0.06, max_fixture_fraction=1.0)  # $6 total
    for i in range(3):
        add_event(conn, f"g{i}")
        add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"), eid=f"g{i}")
        add_book(conn, "fanduel", h2h("2.60", "3.40", "3.50"), eid=f"g{i}")
    result = scan(conn, settings, now=NOW)
    assert len([b for b in result.ev_bets if b.event.event_id.startswith("g")]) == 3
    assert sum(b.sizing.stake for b in result.ev_bets) <= Decimal("6")
    assert any("exposure cap" in b.sizing.reason for b in result.ev_bets)


def test_quarter_lines_are_never_flagged(conn: sqlite3.Connection) -> None:
    """Review #8: 2.25 / 2.75 lines settle half-win/half-loss; never flagged."""
    from soccer_quant.arbforge.scanner.books import is_half_line

    assert is_half_line("2.5")
    assert is_half_line("3")
    assert not is_half_line("2.25")
    assert not is_half_line("x")
    add_book(conn, "draftkings", {"Over": "2.30", "Under": "1.80"}, market="totals", point="2.25")
    add_book(conn, "fanduel", {"Over": "1.80", "Under": "2.30"}, market="totals", point="2.25")
    assert books(conn) == []


def test_reflag_at_new_price_does_not_stack(conn: sqlite3.Connection) -> None:
    from soccer_quant.arbforge.paper import log_scan

    add_book(conn, "pinnacle", h2h("2.08", "3.55", "3.75"))
    add_book(conn, "fanduel", h2h("2.60", "3.40", "3.50"))
    log_scan(conn, scan(conn, S, now=NOW), ev_trusted=False)
    add_book(conn, "fanduel", h2h("2.65", "3.40", "3.50"), at=NOW - timedelta(minutes=1))
    again = scan(conn, S, now=NOW + timedelta(minutes=1))
    home = [b for b in again.ev_bets if b.outcome == "Home"]
    assert home
    assert home[0].sizing.stake == 0
    assert home[0].sizing.reason == "already holding selection"

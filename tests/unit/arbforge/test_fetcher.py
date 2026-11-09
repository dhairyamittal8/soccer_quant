from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import SecretStr

from soccer_quant.arbforge import db
from soccer_quant.arbforge.config import ODDS_API_BASE_URL, ArbForgeSettings
from soccer_quant.arbforge.fetcher import (
    CreditReserveError,
    OddsApiClient,
    normalize_odds,
    normalize_scores,
    odds_sweep,
    redact_url,
    scores_sweep,
)
from soccer_quant.arbforge.fetcher.__main__ import main
from soccer_quant.core.exceptions import (
    ConfigurationError,
    ProviderFetchError,
    ProviderParseError,
    RateLimitError,
)

from .conftest import FakeHttp

KEY = "test-key-do-not-leak"
NOW = datetime(2026, 11, 6, 10, 5, tzinfo=UTC)


def client(http: FakeHttp, reserve: int = 50) -> OddsApiClient:
    return OddsApiClient(http, api_key=SecretStr(KEY), min_credits_reserve=reserve)


class TestRedaction:
    def test_api_key_is_redacted(self) -> None:
        url = f"{ODDS_API_BASE_URL}/sports/x/odds?apiKey={KEY}&markets=h2h,totals"
        safe = redact_url(url)
        assert KEY not in safe
        assert "apiKey=REDACTED" in safe
        assert "markets=h2h,totals" in safe


class TestClient:
    def test_missing_key_is_a_configuration_error(self) -> None:
        with pytest.raises(ConfigurationError, match=r"\.env"):
            OddsApiClient(FakeHttp([]), api_key=SecretStr(""), min_credits_reserve=0)

    def test_odds_request_shape(self, odds_payload: list[dict[str, Any]]) -> None:
        http = FakeHttp([(200, odds_payload, 480)])
        result = client(http).get_odds(
            "soccer_epl", markets=["h2h", "totals"], bookmakers=["draftkings", "pinnacle"]
        )
        url, params = http.calls[0]
        assert url == f"{ODDS_API_BASE_URL}/sports/soccer_epl/odds"
        assert params["oddsFormat"] == "decimal"
        assert params["bookmakers"] == "draftkings,pinnacle"
        assert "apiKey" not in params  # the key goes in a header, never the URL
        assert http.headers[0] == {"x-api-key": KEY}
        assert KEY not in result.url
        assert result.usage.remaining == 480
        assert result.usage.used == 10
        assert result.usage.last == 2

    @pytest.mark.parametrize(
        ("status", "exc"),
        [(401, ConfigurationError), (429, RateLimitError), (500, ProviderFetchError)],
    )
    def test_http_errors_are_translated_without_leaking_key(
        self, status: int, exc: type[Exception]
    ) -> None:
        http = FakeHttp([(status, {"message": "nope"}, None)])
        with pytest.raises(exc) as info:
            client(http).get_odds("soccer_epl", markets=["h2h"], bookmakers=["draftkings"])
        assert KEY not in str(info.value)

    def test_non_json_and_non_list_bodies(self) -> None:
        http = FakeHttp([(200, b"<html>", 400), (200, {"a": 1}, 400)])
        c = client(http)
        with pytest.raises(ProviderParseError):
            c.get_odds("soccer_epl", markets=["h2h"], bookmakers=["draftkings"])
        with pytest.raises(ProviderParseError):
            c.get_odds("soccer_epl", markets=["h2h"], bookmakers=["draftkings"])

    def test_reserve_guard_stops_further_calls(self) -> None:
        http = FakeHttp([(200, [], 49)])
        c = client(http, reserve=50)
        c.get_odds("soccer_epl", markets=["h2h"], bookmakers=["draftkings"])
        with pytest.raises(CreditReserveError):
            c.get_odds("soccer_epl", markets=["h2h"], bookmakers=["draftkings"])
        with pytest.raises(CreditReserveError):
            c.get_scores("soccer_epl")
        assert len(http.calls) == 1

    def test_argument_validation(self) -> None:
        c = client(FakeHttp([]))
        with pytest.raises(ValueError, match="non-empty"):
            c.get_odds("soccer_epl", markets=[], bookmakers=["x"])
        with pytest.raises(ValueError, match="days_from"):
            c.get_scores("soccer_epl", days_from=7)


class TestNormalize:
    def test_quotes_are_typed_and_bad_data_rejected(
        self, odds_payload: list[dict[str, Any]]
    ) -> None:
        out = normalize_odds(odds_payload)
        assert [e.event_id for e in out.events] == ["evt-ars-che", "evt-liv-mci"]
        dk_draw = next(q for q in out.quotes if q.bookmaker == "draftkings" and q.outcome == "Draw")
        assert dk_draw.price == Decimal("3.5")
        assert dk_draw.point == ""
        overs = {q.point for q in out.quotes if q.outcome == "Over"}
        assert overs == {"2.5", "3.5"}
        # betmgm: non-numeric price and price == 1.0 rejected; its Draw kept.
        assert sum("betmgm" in r for r in out.rejected) == 2
        assert any(q.bookmaker == "betmgm" and q.outcome == "Draw" for q in out.quotes)
        assert any("evt-bad" in r for r in out.rejected)

    def test_scores_only_completed(self, scores_payload: list[dict[str, Any]]) -> None:
        rows = normalize_scores(scores_payload)
        assert [(r.event.event_id, r.home_score, r.away_score) for r in rows] == [
            ("evt-ars-che", 2, 1)
        ]


@pytest.fixture
def conn() -> sqlite3.Connection:
    return db.connect(":memory:")


def _settings(**kw: Any) -> ArbForgeSettings:
    return ArbForgeSettings(sports=("soccer_epl", "soccer_spain_la_liga"), **kw)


class TestSweeps:
    def test_odds_sweep_is_idempotent(
        self, conn: sqlite3.Connection, odds_payload: list[dict[str, Any]]
    ) -> None:
        http = FakeHttp([(200, odds_payload, 400), (200, [], 398)])
        report = odds_sweep(client(http), conn, _settings(), clock=lambda: NOW)
        first = report.summaries["soccer_epl"]
        assert first.quotes_inserted > 0
        assert first.quotes_duplicate == 0
        assert report.credits_remaining == 398

        http2 = FakeHttp([(200, odds_payload, 396), (200, [], 394)])
        again = odds_sweep(client(http2), conn, _settings(), clock=lambda: NOW)
        assert again.summaries["soccer_epl"].quotes_inserted == 0
        assert again.summaries["soccer_epl"].quotes_duplicate == first.quotes_inserted
        assert conn.execute("SELECT COUNT(*) FROM api_fetches").fetchone()[0] == 4
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2

    def test_one_failing_sport_does_not_stop_the_sweep(
        self, conn: sqlite3.Connection, odds_payload: list[dict[str, Any]]
    ) -> None:
        http = FakeHttp([(500, {}, 400), (200, odds_payload, 398)])
        report = odds_sweep(client(http), conn, _settings(), clock=lambda: NOW)
        assert "soccer_epl" in report.errors
        assert "soccer_spain_la_liga" in report.summaries

    def test_reserve_stops_the_whole_sweep(self, conn: sqlite3.Connection) -> None:
        http = FakeHttp([(200, [], 10)])
        report = odds_sweep(client(http), conn, _settings(), clock=lambda: NOW)
        assert report.stopped_on_reserve
        assert len(http.calls) == 1

    def test_scores_sweep_records_results_once(
        self, conn: sqlite3.Connection, scores_payload: list[dict[str, Any]]
    ) -> None:
        http = FakeHttp([(200, scores_payload, 300), (500, {}, 300)])
        report = scores_sweep(client(http), conn, _settings(), clock=lambda: NOW)
        assert report.new_results == {"soccer_epl": 1}
        assert "soccer_spain_la_liga" in report.errors
        http2 = FakeHttp([(200, scores_payload, 298), (200, [], 297)])
        again = scores_sweep(client(http2), conn, _settings(), clock=lambda: NOW)
        assert again.new_results["soccer_epl"] == 0

    def test_scores_sweep_reserve(self, conn: sqlite3.Connection) -> None:
        http = FakeHttp([(200, [], 1)])
        report = scores_sweep(client(http), conn, _settings(), clock=lambda: NOW)
        assert report.stopped_on_reserve


class TestCli:
    def test_cost_makes_no_call(self, capsys: pytest.CaptureFixture[str]) -> None:
        http = FakeHttp([])
        assert main(["cost"], http=http) == 0
        assert "credits per odds sweep" in capsys.readouterr().out
        assert http.calls == []

    def test_odds_command_writes_db_and_never_prints_key(
        self,
        tmp_path: Any,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        odds_payload: list[dict[str, Any]],
    ) -> None:
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", KEY)
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__SPORTS", '["soccer_epl"]')
        http = FakeHttp([(200, odds_payload, 400)])
        assert main(["odds"], http=http) == 0
        out = capsys.readouterr()
        assert KEY not in out.out + out.err
        assert "credits_remaining=400" in out.out

    def test_scores_command_reports_reserve_stop(
        self,
        tmp_path: Any,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", KEY)
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__SPORTS", '["soccer_epl","soccer_italy_serie_a"]')
        http = FakeHttp([(200, [], 1)])
        assert main(["scores"], http=http) == 1
        assert "credit reserve" in capsys.readouterr().err


class TestQuoteObservations:
    """Review bug 1: an unchanged price seen by a later fetch must count as fresh."""

    def test_resighted_unchanged_price_is_fresh_and_closes(
        self, conn: sqlite3.Connection, odds_payload: list[dict[str, Any]]
    ) -> None:
        from datetime import timedelta

        from soccer_quant.arbforge.paper import capture_closing_lines, log_scan
        from soccer_quant.arbforge.scanner import load_books, scan

        early = datetime(2026, 11, 7, 7, 0, tzinfo=UTC)  # kickoff 15:00, posted at 06:00
        late = datetime(2026, 11, 7, 14, 55, tzinfo=UTC)
        settings = _settings()
        odds_sweep(
            client(FakeHttp([(200, odds_payload, 400), (200, [], 399)])),
            conn,
            settings,
            clock=lambda: early,
        )
        first = scan(conn, settings, now=early)
        log_scan(conn, first, ev_trusted=False)
        report = odds_sweep(
            client(FakeHttp([(200, odds_payload, 398), (200, [], 397)])),
            conn,
            settings,
            clock=lambda: late,
        )
        assert report.summaries["soccer_epl"].quotes_inserted == 0  # unchanged prices
        fresh = load_books(
            conn, now=late + timedelta(minutes=1), max_quote_age=timedelta(minutes=30)
        )
        assert fresh, "books confirmed one minute ago must be fresh"
        closing = capture_closing_lines(
            conn, settings, now=datetime(2026, 11, 7, 15, 1, tzinfo=UTC)
        )
        assert closing.missing == 0
        assert (
            closing.captured
            == conn.execute(
                "SELECT COUNT(*) FROM paper_bets b JOIN events e USING (event_id) "
                "WHERE e.commence_time <= '2026-11-07T15:01:00+00:00'"
            ).fetchone()[0]
        )

    def test_pulled_market_is_dropped(self, conn: sqlite3.Connection) -> None:
        from datetime import timedelta

        from soccer_quant.arbforge.scanner import load_books

        from .helpers import NOW, add_book, add_event, h2h

        add_event(conn)
        add_book(conn, "draftkings", h2h("2.1", "3.4", "3.6"), at=NOW - timedelta(minutes=10))
        # Later fetch: draftkings still quotes the event (totals) but h2h is gone.
        add_book(
            conn,
            "draftkings",
            {"Over": "1.9", "Under": "1.9"},
            market="totals",
            point="2.5",
            at=NOW - timedelta(minutes=2),
        )
        books = load_books(conn, now=NOW, max_quote_age=timedelta(minutes=30))
        assert [(b.market) for b in books] == ["totals"]

    def test_v1_database_is_migrated(self, tmp_path: Any) -> None:
        path = tmp_path / "v1.sqlite3"
        conn = db.connect(path)
        conn.execute(
            "INSERT INTO events VALUES ('e','soccer_epl','2026-11-08T15:00:00+00:00','A','B')"
        )
        fid = conn.execute(
            "INSERT INTO api_fetches (fetched_at, endpoint, sport_key, status_code) "
            "VALUES (?,?,?,?)",
            ("2026-11-07T10:00:00+00:00", "odds", "soccer_epl", 200),
        ).lastrowid
        conn.execute(
            """INSERT INTO quotes (fetch_id, event_id, bookmaker, market, outcome, point, price,
               book_last_update, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                fid,
                "e",
                "fd",
                "h2h",
                "A",
                "",
                "2.0",
                "2026-11-07T10:00:00+00:00",
                "2026-11-07T10:00:00+00:00",
            ),
        )
        # Simulate a v1 file: no observations recorded, version 1.
        conn.execute("DELETE FROM quote_observations")
        conn.execute("UPDATE schema_version SET version = 1")
        conn.commit()
        conn.close()
        migrated = db.connect(path)
        assert (
            migrated.execute("SELECT version FROM schema_version").fetchone()[0]
            == db.SCHEMA_VERSION
        )
        assert migrated.execute("SELECT COUNT(*) FROM quote_observations").fetchone()[0] == 1


class TestQuotePriceKey:
    """Review round 2 #3: a price change with an unchanged last_update."""

    QUOTE = """INSERT INTO quotes (fetch_id, event_id, bookmaker, market, outcome, point,
               price, book_last_update, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)"""

    def _seed(self, conn: sqlite3.Connection, fetched: str = "2026-11-07T10:00:00+00:00") -> int:
        conn.execute(
            "INSERT OR IGNORE INTO events VALUES "
            "('e','soccer_epl','2026-11-08T15:00:00+00:00','A','B')"
        )
        fid = conn.execute(
            "INSERT INTO api_fetches (fetched_at, endpoint, sport_key, status_code) "
            "VALUES (?,?,?,?)",
            (fetched, "odds", "soccer_epl", 200),
        ).lastrowid
        assert fid is not None
        return fid

    def test_v2_database_rebuilt_with_price_in_key(self, tmp_path: Any) -> None:
        path = tmp_path / "v2.sqlite3"
        conn = db.connect(path)
        conn.execute("DROP TABLE quotes")
        conn.execute(
            """CREATE TABLE quotes (
                quote_id INTEGER PRIMARY KEY AUTOINCREMENT, fetch_id INTEGER NOT NULL,
                event_id TEXT NOT NULL, bookmaker TEXT NOT NULL, market TEXT NOT NULL,
                outcome TEXT NOT NULL, point TEXT NOT NULL DEFAULT '', price TEXT NOT NULL,
                book_last_update TEXT NOT NULL, fetched_at TEXT NOT NULL,
                UNIQUE (event_id, bookmaker, market, outcome, point, book_last_update))"""
        )
        fid = self._seed(conn)
        at = "2026-11-07T10:00:00+00:00"
        conn.execute(self.QUOTE, (fid, "e", "fd", "h2h", "A", "", "2.0", at, at))
        conn.execute("INSERT INTO quote_observations VALUES (1, ?, ?)", (fid, at))
        conn.execute("UPDATE schema_version SET version = 2")
        conn.commit()
        conn.close()

        migrated = db.connect(path)
        assert migrated.execute("SELECT version FROM schema_version").fetchone()[0] == 3
        row = migrated.execute("SELECT quote_id, price FROM quotes").fetchone()
        assert (row["quote_id"], row["price"]) == (1, "2.0")
        fid2 = self._seed(migrated, "2026-11-07T10:05:00+00:00")
        migrated.execute(self.QUOTE, (fid2, "e", "fd", "h2h", "A", "", "2.4", at, at))
        # The first-observation trigger survived the rebuild.
        assert migrated.execute("SELECT COUNT(*) FROM quote_observations").fetchone()[0] == 2
        assert migrated.execute("PRAGMA foreign_key_check").fetchall() == []
        migrated.commit()
        migrated.close()
        assert db.connect(path).execute("SELECT COUNT(*) FROM quotes").fetchone()[0] == 2

    def test_changed_price_same_last_update_is_current(self) -> None:
        conn = db.connect(":memory:")
        at = "2026-11-07T10:00:00+00:00"
        f1 = self._seed(conn, at)
        conn.execute(self.QUOTE, (f1, "e", "fd", "h2h", "A", "", "2.0", at, at))
        f2 = self._seed(conn, "2026-11-07T10:05:00+00:00")
        cur = conn.execute(
            self.QUOTE.replace("INSERT", "INSERT OR IGNORE"),
            (f2, "e", "fd", "h2h", "A", "", "2.4", at, "2026-11-07T10:05:00+00:00"),
        )
        assert cur.rowcount == 1
        latest = conn.execute(
            """SELECT q.price FROM quote_observations o JOIN quotes q USING (quote_id)
               ORDER BY o.fetched_at DESC LIMIT 1"""
        ).fetchone()
        assert latest["price"] == "2.4"


class TestReserveReview2:
    """Review round 2 #4 and #5."""

    def test_seeded_remaining_blocks_first_call(self) -> None:
        http = FakeHttp([(200, [], 4)])
        c = OddsApiClient(http, api_key=SecretStr(KEY), min_credits_reserve=50, known_remaining=10)
        with pytest.raises(CreditReserveError):
            c.get_odds("soccer_epl", markets=["h2h"], bookmakers=["draftkings"])
        assert http.calls == []

    def test_guard_counts_the_next_calls_cost(self) -> None:
        books = [f"b{i}" for i in range(12)]  # 2 groups x 3 markets = 6 credits
        c = OddsApiClient(
            FakeHttp([(200, [], 51)]),
            api_key=SecretStr(KEY),
            min_credits_reserve=50,
            known_remaining=57,
        )
        c.get_odds("soccer_epl", markets=["h2h"], bookmakers=["draftkings"])  # 57-1 >= 50
        with pytest.raises(CreditReserveError, match="6 for this call"):
            c.get_odds("soccer_epl", markets=["h2h", "totals", "btts"], bookmakers=books)

    def test_cli_seeds_from_db_and_record_logs_credits(
        self,
        tmp_path: Any,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        dbp = tmp_path / "af.sqlite3"
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", KEY)
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(dbp))
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__SPORTS", '["soccer_epl"]')
        assert (
            main(["record", "--fixture-dir", str(tmp_path / "fx")], http=FakeHttp([(200, [], 300)]))
            == 0
        )
        conn = db.connect(dbp)
        row = conn.execute("SELECT endpoint, credits_remaining FROM api_fetches").fetchone()
        assert (row["endpoint"], row["credits_remaining"]) == ("odds", 300)
        conn.execute("UPDATE api_fetches SET credits_remaining = 10")  # plain table
        conn.commit()
        conn.close()
        http = FakeHttp([(200, [], 5)])
        assert main(["odds"], http=http) == 1
        assert http.calls == []
        assert "credit reserve" in capsys.readouterr().err

    def test_httpx_logger_never_logs_key_urls_at_info(self) -> None:
        import logging

        logging.getLogger("httpx").setLevel(logging.NOTSET)
        client(FakeHttp([]))
        assert logging.getLogger("httpx").level == logging.WARNING
        assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)

    def test_infinite_header_is_ignored(self) -> None:
        from soccer_quant.arbforge.fetcher.odds_api import CreditUsage

        assert CreditUsage.from_headers({"x-requests-remaining": "inf"}).remaining is None


def test_event_names_kept_from_first_sighting() -> None:
    """Review 3 #1: bets store the outcome name as flagged; a rename must not
    change what they settle against."""
    from soccer_quant.arbforge.fetcher.normalize import EventRow
    from soccer_quant.arbforge.fetcher.store import upsert_event

    conn = db.connect(":memory:")
    t = datetime(2026, 11, 8, 15, tzinfo=UTC)
    upsert_event(conn, EventRow("e", "soccer_epl", t, "Man Utd", "Chelsea"))
    upsert_event(conn, EventRow("e", "soccer_epl", t, "Manchester United", "Chelsea"))
    row = conn.execute("SELECT home_team FROM events").fetchone()
    assert row["home_team"] == "Man Utd"

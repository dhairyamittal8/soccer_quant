from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from soccer_quant.arbforge import db
from soccer_quant.arbforge.config import ODDS_API_BASE_URL, ArbForgeSettings
from soccer_quant.config.settings import Settings


class TestArbForgeSettings:
    def test_defaults_match_the_hard_rules(self) -> None:
        s = ArbForgeSettings()
        assert s.bankroll == Decimal("100")
        assert s.kelly_fraction == 0.25
        assert s.max_bet_fraction == 0.05
        assert s.max_stake == Decimal("5.00")

    def test_only_odds_host_is_the_odds_api(self) -> None:
        assert ODDS_API_BASE_URL == "https://api.the-odds-api.com/v4"
        assert "odds_api_base_url" not in ArbForgeSettings.model_fields

    def test_key_is_secret_and_never_rendered(self) -> None:
        s = ArbForgeSettings(odds_api_key="super-secret-value")  # type: ignore[arg-type]
        assert "super-secret-value" not in repr(s)
        assert "super-secret-value" not in str(s.model_dump())

    def test_credit_estimate_counts_book_groups(self) -> None:
        s = ArbForgeSettings()
        assert len(s.all_books) <= 10
        assert s.book_groups == 1
        assert s.credits_per_sweep == 6 * 2
        eleven = ArbForgeSettings(bettable_books=tuple(f"b{i}" for i in range(10)))
        assert eleven.book_groups == 2

    def test_min_bet_must_be_a_stake_step_multiple(self) -> None:
        with pytest.raises(ValidationError):
            ArbForgeSettings(min_bet=Decimal("1.25"), stake_step=Decimal("0.50"))

    def test_book_cannot_be_both_bettable_and_sharp(self) -> None:
        with pytest.raises(ValidationError):
            ArbForgeSettings(bettable_books=("pinnacle",), sharp_books=("pinnacle",))

    def test_nested_into_root_settings_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", "from-env")
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__BANKROLL", "250")
        settings = Settings()
        assert settings.arbforge.odds_api_key.get_secret_value() == "from-env"
        assert settings.arbforge.bankroll == Decimal("250")


@pytest.fixture
def conn() -> sqlite3.Connection:
    return db.connect(":memory:")


def _insert_bet(conn: sqlite3.Connection) -> int:
    conn.execute(
        "INSERT INTO events VALUES ('e1','soccer_epl','2026-11-07T15:00:00+00:00','A','B')"
    )
    cur = conn.execute(
        """INSERT INTO paper_bets (flagged_at, kind, group_id, event_id, bookmaker, market,
           outcome, price, stake, fair_probability, expected_value, probability_source,
           trusted, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            "2026-11-06T10:00:00+00:00",
            "ev",
            "g1",
            "e1",
            "draftkings",
            "h2h",
            "A",
            "2.20",
            "2.00",
            0.5,
            0.1,
            "pinnacle",
            1,
            "test",
        ),
    )
    assert cur.lastrowid is not None
    return cur.lastrowid


class TestDatabase:
    def test_migrate_is_idempotent(self, conn: sqlite3.Connection) -> None:
        db.migrate(conn)
        db.migrate(conn)
        assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1

    def test_schema_version_mismatch_is_refused(self, conn: sqlite3.Connection) -> None:
        conn.execute("UPDATE schema_version SET version = 999")
        with pytest.raises(RuntimeError, match="schema version"):
            db.migrate(conn)

    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE paper_bets SET stake = '999'",
            "DELETE FROM paper_bets",
        ],
    )
    def test_paper_bets_are_append_only(self, conn: sqlite3.Connection, statement: str) -> None:
        _insert_bet(conn)
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(statement)

    def test_closing_line_and_settlement_are_append_only(self, conn: sqlite3.Connection) -> None:
        bet_id = _insert_bet(conn)
        conn.execute(
            "INSERT INTO bet_closing_lines VALUES (?, '2.10', 0.47, '2026-11-07T14:55:00+00:00')",
            (bet_id,),
        )
        conn.execute(
            "INSERT INTO bet_settlements VALUES (?, 'win', '2.40', '2026-11-07T17:00:00+00:00')",
            (bet_id,),
        )
        for table in ("bet_closing_lines", "bet_settlements"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(f"DELETE FROM {table}")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO bet_settlements VALUES (?, 'loss', '-2', '2026-11-08T00:00:00+00:00')",
                (bet_id,),
            )

    def test_foreign_keys_are_enforced(self, conn: sqlite3.Connection) -> None:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO results VALUES ('missing', 1, 0, '2026-11-07T17:00:00+00:00')"
            )

    def test_file_database_creates_parent_dir(self, tmp_path: Path) -> None:
        path = tmp_path / "nested" / "af.sqlite3"
        db.connect(path).close()
        assert path.exists()


class TestTimestamps:
    def test_round_trip_normalizes_to_utc(self) -> None:
        ist = timezone(timedelta(hours=5, minutes=30))
        value = datetime(2026, 11, 6, 15, 30, tzinfo=ist)
        text = db.to_iso(value)
        assert text == "2026-11-06T10:00:00+00:00"
        assert db.from_iso(text) == value
        assert db.from_iso("2026-11-06T10:00:00Z") == datetime(2026, 11, 6, 10, tzinfo=UTC)

    def test_naive_timestamps_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="timezone"):
            db.to_iso(datetime(2026, 1, 1))
        with pytest.raises(ValueError, match="timezone"):
            db.from_iso("2026-01-01T00:00:00")

    def test_utc_now_is_aware(self) -> None:
        assert db.utc_now().tzinfo is not None


def test_connect_does_not_rewrite_the_schema(tmp_path: Path) -> None:
    """Review 4 #2: the view was dropped and re-created on every connect."""
    path = tmp_path / "af.sqlite3"
    db.connect(path).close()
    first = db.connect(path)
    cookie = first.execute("PRAGMA schema_version").fetchone()[0]
    first.close()
    second = db.connect(path)
    assert second.execute("PRAGMA schema_version").fetchone()[0] == cookie


def test_concurrent_connects_and_reads(tmp_path: Path) -> None:
    import threading

    path = tmp_path / "af.sqlite3"
    db.connect(path).close()
    errors: list[BaseException] = []

    def work() -> None:
        try:
            for _ in range(20):
                c = db.connect(path)
                c.execute("SELECT COUNT(*) FROM effective_settlements").fetchone()
                c.close()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []

"""`arbforge doctor` readiness checks (backlog #33). No network."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr

from soccer_quant.arbforge import db
from soccer_quant.arbforge.__main__ import main
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.doctor import FAIL, OK, WARN, diagnose, render
from soccer_quant.arbforge.models.synthetic import write_league

NOW = datetime(2026, 11, 6, 19, tzinfo=UTC)
KEY = "doctor-secret-key"


def by_name(checks: list) -> dict[str, str]:  # type: ignore[type-arg]
    return {c.name: c.status for c in checks}


def test_fresh_checkout(tmp_path: Path) -> None:
    conn = db.connect(":memory:")
    checks = diagnose(conn, ArbForgeSettings(), now=NOW, data_dir=tmp_path / "none")
    s = by_name(checks)
    assert s["odds api key"] == FAIL
    assert s["db schema"] == OK
    assert s["history csvs"] == FAIL
    assert s["odds data"] == WARN
    assert s["trust gate"] == WARN
    assert s["paper ledger"] == WARN
    out = render(checks)
    assert "2 failing" in out
    assert "backtest --csv" in out


def test_ready_state_and_key_never_shown(tmp_path: Path) -> None:
    data = tmp_path / "fd"
    write_league(data / "E0.csv", seasons=3, teams=6, seed=1, mark=False)
    conn = db.connect(":memory:")
    conn.execute(
        "INSERT INTO api_fetches (fetched_at, endpoint, sport_key, status_code, "
        "credits_remaining) VALUES (?,?,?,?,?)",
        (db.to_iso(NOW - timedelta(minutes=5)), "odds", "soccer_epl", 200, 400),
    )
    conn.execute(
        "INSERT INTO model_gate_results (evaluated_at, model_name, passed, report_json) "
        "VALUES (?,?,?,?)",
        (db.to_iso(NOW), "consensus_ev", 1, "{}"),
    )
    settings = ArbForgeSettings(odds_api_key=SecretStr(KEY))
    checks = diagnose(conn, settings, now=NOW, data_dir=data, probe=lambda _: 200)
    s = by_name(checks)
    for name in ("odds api key", "history csvs", "odds data", "credits", "trust gate"):
        assert s[name] == OK, name
    assert all(v == OK for k, v in s.items() if k.startswith("network"))
    assert KEY not in render(checks)


def test_synthetic_and_thin_history(tmp_path: Path) -> None:
    conn = db.connect(":memory:")
    marked = tmp_path / "a"
    write_league(marked / "E0.csv", seasons=3, teams=6, seed=1)
    assert (
        by_name(diagnose(conn, ArbForgeSettings(), now=NOW, data_dir=marked))["history csvs"]
        == FAIL
    )
    thin = tmp_path / "b"
    write_league(thin / "E0.csv", seasons=2, teams=6, seed=1, mark=False)
    assert (
        by_name(diagnose(conn, ArbForgeSettings(), now=NOW, data_dir=thin))["history csvs"] == WARN
    )


def test_network_probe_reports_blocked_hosts(tmp_path: Path) -> None:
    def probe(url: str) -> int:
        if "odds" in url:
            return 403
        raise ConnectionError("refused")

    conn = db.connect(":memory:")
    checks = diagnose(conn, ArbForgeSettings(), now=NOW, data_dir=tmp_path, probe=probe)
    net = [c for c in checks if c.name.startswith("network")]
    assert [c.status for c in net] == [FAIL, FAIL]
    assert "allow this host" in render(checks)


def test_cli_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", "")
    assert main(["doctor", "--data-dir", str(tmp_path)]) == 1
    assert "odds api key" in capsys.readouterr().out


def test_doctor_is_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review 3: doctor created and migrated the DB; it must do neither."""
    path = tmp_path / "af.sqlite3"
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(path))
    main(["doctor", "--data-dir", str(tmp_path)])
    assert not path.exists()
    assert "no database yet" in capsys.readouterr().out

    conn = db.connect(path)
    conn.execute("UPDATE schema_version SET version = 99")
    conn.commit()
    conn.close()
    assert main(["doctor", "--data-dir", str(tmp_path)]) == 1  # no traceback
    out = capsys.readouterr().out
    assert "version 99 (expected" in out
    import sqlite3

    raw = sqlite3.connect(path)
    assert raw.execute("SELECT version FROM schema_version").fetchone()[0] == 99


def test_open_readonly_escapes_odd_paths(tmp_path: Path) -> None:
    from soccer_quant.arbforge.doctor import open_readonly

    path = tmp_path / "we#ird?%dir" / "af.sqlite3"
    db.connect(path).close()
    conn = open_readonly(path)
    assert conn is not None
    assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == db.SCHEMA_VERSION
    with pytest.raises(Exception, match="readonly"):
        conn.execute("DELETE FROM api_fetches")
    assert open_readonly(Path(":memory:")) is None


def test_missing_view_is_a_warning_not_a_crash(tmp_path: Path) -> None:
    """Found on real data: a DB without the view crashed doctor's ledger check."""
    import sqlite3

    from soccer_quant.arbforge.doctor import open_readonly

    path = tmp_path / "af.sqlite3"
    db.connect(path).close()
    raw = sqlite3.connect(path)
    raw.execute("DROP VIEW effective_settlements")
    raw.commit()
    raw.close()
    conn = open_readonly(path)
    checks = diagnose(conn, ArbForgeSettings(), now=NOW, data_dir=tmp_path)
    assert by_name(checks)["db schema"] == WARN
    assert "paper ledger" not in by_name(checks)

"""Persistent Bonferroni trial ledger (backlog #32)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.backtest.__main__ import main
from soccer_quant.arbforge.backtest.trials import log_trials, prior_trials
from soccer_quant.arbforge.models.synthetic import write_league

NOW = datetime(2026, 11, 6, tzinfo=UTC)


def test_rerunning_same_code_adds_nothing_new_code_adds_a_trial() -> None:
    conn = db.connect(":memory:")
    assert prior_trials(conn, ["elo", "consensus_ev"], "c1") == 0
    log_trials(conn, ["elo", "consensus_ev"], code="c1", data="d", now=NOW)
    assert prior_trials(conn, ["elo", "consensus_ev"], "c1") == 0  # same versions re-run
    assert prior_trials(conn, ["poisson", "consensus_ev"], "c1") == 1  # elo was tried
    assert prior_trials(conn, ["elo", "consensus_ev"], "c2") == 2  # code changed: both new
    log_trials(conn, ["elo"], code="c1", data="d", now=NOW)  # duplicates are distinct-ed
    assert prior_trials(conn, ["x"], "c3") == 2


def test_trial_ledger_is_append_only() -> None:
    conn = db.connect(":memory:")
    log_trials(conn, ["elo"], code="c", data="d", now=NOW)
    with pytest.raises(Exception, match="append-only"):
        conn.execute("DELETE FROM backtest_trials")


def test_cli_counts_earlier_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
    csv = write_league(tmp_path / "E0.csv", seasons=4, teams=12, seed=5, mark=False)
    base = ["--csv", str(csv), "--totals-models", "", "--ruin-sims", "0", "--no-cache"]

    def trials(models: str) -> int:
        assert main([*base, "--models", models]) == 0
        out = capsys.readouterr().out
        return int(out.split("Bonferroni trials: ")[1].split()[0])

    assert trials("elo") == 2  # elo + consensus_ev
    assert trials("elo") == 2  # identical re-run
    assert trials("poisson") == 3  # poisson + consensus_ev + earlier elo
    conn = db.connect(tmp_path / "af.sqlite3")
    assert conn.execute("SELECT COUNT(*) FROM backtest_trials").fetchone()[0] == 6


def test_synthetic_runs_are_not_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
    csv = write_league(tmp_path / "E0.csv", seasons=4, teams=12, seed=5)  # marked synthetic
    assert (
        main(["--csv", str(csv), "--models", "elo", "--totals-models", "", "--ruin-sims", "0"]) == 0
    )
    capsys.readouterr()
    conn = db.connect(tmp_path / "af.sqlite3")
    assert conn.execute("SELECT COUNT(*) FROM backtest_trials").fetchone()[0] == 0

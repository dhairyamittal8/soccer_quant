from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.fetcher.__main__ import main
from soccer_quant.arbforge.fetcher.planner import (
    done_keys,
    due_fetches,
    kickoffs_from_db,
    last_credits_remaining,
    mark_ran,
    plan_fetches,
)

from .conftest import FakeHttp

NOW = datetime(2026, 11, 7, 6, 0, tzinfo=UTC)
S = ArbForgeSettings(sports=("soccer_epl", "soccer_spain_la_liga"))
COST = len(S.markets) * S.book_groups


def ko(hours: float) -> datetime:
    return NOW + timedelta(hours=hours)


def test_clusters_closing_and_prematch() -> None:
    kickoffs = {
        "soccer_epl": [ko(6), ko(6.25), ko(9), ko(30)],  # 15:00/15:15 cluster, 18:00, next day
        "soccer_spain_la_liga": [ko(100)],  # beyond 48h horizon
    }
    plan = plan_fetches(kickoffs, now=NOW, settings=S, credits_remaining=None)
    closing = [f for f in plan.fetches if f.kind == "closing"]
    assert [f.at for f in closing] == [
        ko(6) - timedelta(minutes=5),
        ko(9) - timedelta(minutes=5),
        ko(30) - timedelta(minutes=5),
    ]
    prematch = [f for f in plan.fetches if f.kind == "prematch"]
    assert len(prematch) == 2  # two fixture days
    assert prematch[0].at == NOW  # first kickoff < 6h away: sweep now
    assert all(f.sport_key == "soccer_epl" for f in plan.fetches)
    assert plan.credits == COST * len(plan.fetches)
    assert plan.dropped == []


def test_budget_drops_prematch_first() -> None:
    kickoffs = {"soccer_epl": [ko(6), ko(9), ko(30)]}
    reserve = S.min_credits_reserve
    # Room for exactly the three closing sweeps.
    plan = plan_fetches(kickoffs, now=NOW, settings=S, credits_remaining=reserve + 3 * COST)
    assert {f.kind for f in plan.fetches} == {"closing"}
    assert {f.kind for f in plan.dropped} == {"prematch"}
    # Room for one sweep only: the earliest closing survives.
    tight = plan_fetches(kickoffs, now=NOW, settings=S, credits_remaining=reserve + COST)
    assert [(f.kind, f.at) for f in tight.fetches] == [("closing", ko(6) - timedelta(minutes=5))]
    broke = plan_fetches(kickoffs, now=NOW, settings=S, credits_remaining=reserve)
    assert broke.fetches == []


def test_due_runs_once(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "x.sqlite3")
    plan = plan_fetches({"soccer_epl": [ko(6)]}, now=NOW, settings=S, credits_remaining=None)
    closing = next(f for f in plan.fetches if f.kind == "closing")
    at = closing.at + timedelta(minutes=1)
    assert closing in due_fetches(conn, plan, now=at)
    mark_ran(conn, closing, now=at)
    assert closing not in due_fetches(conn, plan, now=at)
    # Past its deadline (kickoff): skipped, never run late.
    other = plan_fetches({"soccer_epl": [ko(6)]}, now=NOW, settings=S, credits_remaining=None)
    conn2 = db.connect(tmp_path / "y.sqlite3")
    assert due_fetches(conn2, other, now=ko(6) + timedelta(minutes=1)) == []


def test_late_prematch_runs_once_across_ticks(tmp_path: Path) -> None:
    """Regression: a prematch sweep whose ideal time has passed (kickoff < 6h
    away) must run once and not be re-planned on every cron tick."""
    conn = db.connect(tmp_path / "x.sqlite3")
    kickoffs = {"soccer_epl": [ko(3)]}
    runs = 0
    for minute in range(0, 60, 5):  # an hour of 5-minute cron ticks
        now = NOW + timedelta(minutes=minute)
        plan = plan_fetches(kickoffs, now=now, settings=S, credits_remaining=None)
        for f in due_fetches(conn, plan, now=now):
            assert f.kind == "prematch"
            mark_ran(conn, f, now=now)
            runs += 1
    assert runs == 1


def test_db_helpers(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "x.sqlite3")
    assert last_credits_remaining(conn) is None
    conn.execute("INSERT INTO events VALUES ('e','soccer_epl',?,'A','B')", (db.to_iso(ko(3)),))
    conn.execute("INSERT INTO events VALUES ('old','soccer_epl',?,'C','D')", (db.to_iso(ko(-3)),))
    conn.execute(
        "INSERT INTO api_fetches (fetched_at, endpoint, sport_key, status_code, credits_remaining)"
        " VALUES (?,?,?,?,?)",
        (db.to_iso(NOW), "odds", "soccer_epl", 200, 321),
    )
    # Earlier kickoffs within 24h are included: they anchor stable fetch keys.
    assert sorted(kickoffs_from_db(conn, now=NOW)["soccer_epl"]) == [ko(-3), ko(3)]
    assert last_credits_remaining(conn) == 321


def _events_payload() -> list[dict[str, Any]]:
    kick = (datetime.now(UTC) + timedelta(hours=3)).isoformat().replace("+00:00", "Z")
    return [
        {
            "id": "e1",
            "sport_key": "soccer_epl",
            "commence_time": kick,
            "home_team": "A",
            "away_team": "B",
        },
        {"id": "bad", "sport_key": "soccer_epl"},
    ]


def test_cli_events_plan_due(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", "k")
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__SPORTS", '["soccer_epl"]')
    # The events endpoint is free: it works even when credits are below the reserve.
    assert main(["events"], http=FakeHttp([(200, _events_payload(), 3)])) == 0
    assert "soccer_epl: events=1" in capsys.readouterr().out
    assert main(["plan"]) == 0
    out = capsys.readouterr()
    # 3 credits left < reserve: every planned fetch is dropped (and reported).
    assert "planned=0" in out.out
    assert "DROPPED (budget)" in out.err
    assert "prematch" in out.err
    http = FakeHttp([])
    assert main(["due"], http=http) == 0
    assert "due=0" in capsys.readouterr().out
    assert http.calls == []


def test_cli_events_all_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", "k")
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__SPORTS", '["soccer_epl"]')
    assert main(["events"], http=FakeHttp([(500, {}, None)])) == 1
    assert "ERROR" in capsys.readouterr().err


def test_full_matchday_runs_each_fetch_once(tmp_path: Path) -> None:
    """Review #4: prematch keys must not shift as the day's kickoffs pass."""
    conn = db.connect(tmp_path / "x.sqlite3")
    day = datetime(2026, 11, 7, tzinfo=UTC)
    kicks = [day + timedelta(hours=h) for h in (12.5, 15, 17.5, 20)]
    runs: list[tuple[str, str]] = []
    t = day + timedelta(hours=5)
    while t < day + timedelta(hours=22):
        plan = plan_fetches(
            {"soccer_epl": kicks}, now=t, settings=S, credits_remaining=None, done=done_keys(conn)
        )
        for f in due_fetches(conn, plan, now=t):
            mark_ran(conn, f, now=t)
            runs.append((f.kind, f.at.strftime("%H:%M")))
        t += timedelta(minutes=5)
    assert runs.count(("prematch", "06:30")) == 1
    assert sum(k == "prematch" for k, _ in runs) == 1
    assert sorted(a for k, a in runs if k == "closing") == ["12:25", "14:55", "17:25", "19:55"]


def test_budget_ignores_fetches_already_run(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "x.sqlite3")
    kickoffs = {"soccer_epl": [ko(6), ko(9)]}
    full = plan_fetches(kickoffs, now=NOW, settings=S, credits_remaining=None)
    for f in full.fetches:
        if f.kind == "prematch":
            mark_ran(conn, f, now=NOW)
    reserve = S.min_credits_reserve
    plan = plan_fetches(
        kickoffs, now=NOW, settings=S, credits_remaining=reserve + 2 * COST, done=done_keys(conn)
    )
    assert [f.kind for f in plan.fetches] == ["closing", "closing"]
    assert plan.dropped == []


def test_failed_due_sweep_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", "k")
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__SPORTS", '["soccer_epl"]')
    assert main(["events"], http=FakeHttp([(200, _events_payload(), 400)])) == 0
    assert main(["due"], http=FakeHttp([(500, {}, 399)])) == 0  # sweep fails
    retry = FakeHttp([(200, [], 398)])
    assert main(["due"], http=retry) == 0
    assert len(retry.calls) == 1  # still due: retried
    capsys.readouterr()


def test_closing_lead_follows_settings_for_hourly_runs() -> None:
    """Hourly scheduled ticks need a closing window longer than an hour."""
    ko = NOW + timedelta(hours=2)
    hourly = ArbForgeSettings(sports=("soccer_epl",), closing_lead_minutes=65)
    plan = plan_fetches({"soccer_epl": [ko]}, now=NOW, settings=hourly, credits_remaining=None)
    closing = [f for f in plan.fetches if f.kind == "closing"]
    assert [f.at for f in closing] == [ko - timedelta(minutes=65)]
    default = plan_fetches(
        {"soccer_epl": [ko]},
        now=NOW,
        settings=ArbForgeSettings(sports=("soccer_epl",)),
        credits_remaining=None,
    )
    assert [f.at for f in default.fetches if f.kind == "closing"] == [ko - timedelta(minutes=5)]

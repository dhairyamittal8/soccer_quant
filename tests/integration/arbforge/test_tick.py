"""`fetcher tick`: the whole paper loop in one cron command (backlog #39).

Real SQLite file, scripted HttpClient, no network.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.fetcher.__main__ import main as fetcher
from soccer_quant.arbforge.fetcher.planner import sports_needing_events, sports_needing_scores
from soccer_quant.data.providers.http import HttpResponse


@dataclass
class Http:
    """Scripted stand-in for The Odds API (same as test_cli_chain)."""

    responses: list[tuple[Any, int]]
    paths: list[str] = field(default_factory=list)

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        self.paths.append(url.split("/v4")[1])
        body, remaining = self.responses.pop(0)
        return HttpResponse(
            status_code=200,
            content=json.dumps(body).encode(),
            headers={"x-requests-remaining": str(remaining)},
            url=f"{url}?{urlencode(dict(params or {}))}",
        )


def iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "af.sqlite3"
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", "k")
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(path))
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__SPORTS", '["soccer_epl"]')
    return path


def _flag(conn: Any, eid: str, kickoff: datetime) -> None:
    conn.execute(
        "INSERT INTO events VALUES (?,?,?,?,?)", (eid, "soccer_epl", db.to_iso(kickoff), "A", "B")
    )
    conn.execute(
        """INSERT INTO paper_bets (flagged_at, kind, group_id, event_id, bookmaker, market,
           outcome, point, price, stake, fair_probability, expected_value,
           probability_source, trusted, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            db.to_iso(kickoff - timedelta(hours=2)),
            "ev",
            eid,
            eid,
            "fanduel",
            "h2h",
            "A",
            "",
            "2.50",
            "4.00",
            0.45,
            0.12,
            "sharp:pinnacle",
            1,
            "t",
        ),
    )


def test_scores_only_when_a_flagged_match_should_be_over() -> None:
    now = datetime(2026, 11, 7, 18, tzinfo=UTC)
    conn = db.connect(":memory:")
    _flag(conn, "late", now - timedelta(hours=1))  # still in play
    assert sports_needing_scores(conn, now=now) == []
    _flag(conn, "done", now - timedelta(hours=3))
    assert sports_needing_scores(conn, now=now) == ["soccer_epl"]
    conn.execute(
        "INSERT INTO api_fetches (fetched_at, endpoint, sport_key, status_code) VALUES (?,?,?,?)",
        (db.to_iso(now - timedelta(minutes=20)), "scores", "soccer_epl", 200),
    )
    assert sports_needing_scores(conn, now=now) == []  # fetched < 1h ago
    conn.execute("INSERT INTO results VALUES ('done', 1, 0, ?)", (db.to_iso(now),))
    conn.execute("INSERT INTO results VALUES ('late', 0, 0, ?)", (db.to_iso(now),))
    assert sports_needing_scores(conn, now=now + timedelta(hours=2)) == []  # resolved


def test_tick_fetches_scores_and_settles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _env(monkeypatch, tmp_path)
    now = datetime.now(UTC)
    kickoff = now - timedelta(hours=3)
    conn = db.connect(path)
    _flag(conn, "evt-1", kickoff)
    conn.commit()
    conn.close()
    scores = [
        {
            "id": "evt-1",
            "sport_key": "soccer_epl",
            "commence_time": iso(kickoff),
            "completed": True,
            "home_team": "A",
            "away_team": "B",
            "scores": [{"name": "A", "score": "2"}, {"name": "B", "score": "0"}],
            "last_update": iso(now),
        }
    ]
    event = {k: scores[0][k] for k in ("id", "sport_key", "commence_time")}
    event |= {"home_team": "A", "away_team": "B"}
    http = Http([([event], 400), (scores, 390)])
    assert fetcher(["tick"], http=http) == 0
    # Free events refresh first (none on record), then the 2-credit scores call.
    assert http.paths == ["/sports/soccer_epl/events", "/sports/soccer_epl/scores"]
    out = capsys.readouterr().out
    assert "settled=1" in out
    conn = db.connect(path)
    assert conn.execute("SELECT result FROM effective_settlements").fetchone()["result"] == "win"

    # Next tick: events are fresh, nothing due or to settle: no call at all.
    http2 = Http([])
    assert fetcher(["tick"], http=http2) == 0
    assert http2.paths == []
    assert "settled=0" in capsys.readouterr().out


def test_events_refreshed_every_six_hours() -> None:
    now = datetime(2026, 11, 7, 18, tzinfo=UTC)
    conn = db.connect(":memory:")
    sports = ("soccer_epl", "soccer_spain_la_liga")
    assert sports_needing_events(conn, sports, now=now) == list(sports)
    conn.execute(
        "INSERT INTO api_fetches (fetched_at, endpoint, sport_key, status_code) VALUES (?,?,?,?)",
        (db.to_iso(now - timedelta(hours=2)), "events", "soccer_epl", 200),
    )
    assert sports_needing_events(conn, sports, now=now) == ["soccer_spain_la_liga"]
    assert sports_needing_events(conn, sports, now=now + timedelta(hours=5)) == list(sports)


def test_never_completed_match_stops_costing_credits() -> None:
    """Review 4 #5: a postponed match burned a scores call every hour."""
    from soccer_quant.arbforge.fetcher.planner import MAX_SCORE_ATTEMPTS, stuck_events

    now = datetime(2026, 11, 7, 18, tzinfo=UTC)
    conn = db.connect(":memory:")
    _flag(conn, "postponed", now - timedelta(hours=10))
    calls = 0
    t = now
    for _ in range(48):  # two days of hourly ticks
        if sports_needing_scores(conn, now=t):
            calls += 1
            conn.execute(
                "INSERT INTO api_fetches (fetched_at, endpoint, sport_key, status_code) "
                "VALUES (?,?,?,?)",
                (db.to_iso(t), "scores", "soccer_epl", 200),
            )
        t += timedelta(hours=1)
    assert calls == MAX_SCORE_ATTEMPTS
    assert stuck_events(conn, now=t) == ["postponed"]


def test_overlapping_ticks_are_serialised(tmp_path: Path) -> None:
    """Review 4 #3: two ticks at once could double-log a flag."""
    from soccer_quant.arbforge.fetcher.__main__ import _tick_lock

    path = tmp_path / "af.sqlite3"
    with _tick_lock(path) as first:
        assert first
        with _tick_lock(path) as second:
            assert not second
    with _tick_lock(path) as again:
        assert again


def test_ledger_enforces_one_row_per_flag(tmp_path: Path) -> None:
    import sqlite3

    conn = db.connect(tmp_path / "af.sqlite3")
    _flag(conn, "e1", datetime(2026, 11, 7, 15, tzinfo=UTC))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """INSERT INTO paper_bets (flagged_at, kind, group_id, event_id, bookmaker, market,
               outcome, point, price, stake, fair_probability, expected_value,
               probability_source, trusted, reason)
               SELECT flagged_at, kind, group_id, event_id, bookmaker, market, outcome, point,
                      price, stake, fair_probability, expected_value, probability_source,
                      trusted, reason FROM paper_bets"""
        )

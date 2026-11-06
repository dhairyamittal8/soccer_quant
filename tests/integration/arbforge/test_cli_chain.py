"""CLI chain as cron and a human would run it, through the real entry points:

fetcher events (free) → fetcher plan → fetcher due (runs the prematch sweep)
→ arbforge scan (logs flags) → fetcher due again (nothing new) → arbforge report.

No network: a scripted HttpClient stands in for The Odds API.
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

from soccer_quant.arbforge.__main__ import main as arbforge
from soccer_quant.arbforge.fetcher.__main__ import main as fetcher
from soccer_quant.data.providers.http import HttpResponse


@dataclass
class Http:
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


def test_cron_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", "k")
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__SPORTS", '["soccer_epl"]')
    now = datetime.now(UTC)
    kickoff = now + timedelta(hours=3)  # < 6h away: the prematch sweep is due now
    event = {
        "id": "evt-1",
        "sport_key": "soccer_epl",
        "commence_time": iso(kickoff),
        "home_team": "Arsenal",
        "away_team": "Chelsea",
    }

    def book(key: str, h: float, d: float, a: float) -> dict[str, Any]:
        at = iso(now - timedelta(minutes=1))
        return {
            "key": key,
            "last_update": at,
            "markets": [
                {
                    "key": "h2h",
                    "last_update": at,
                    "outcomes": [
                        {"name": "Arsenal", "price": h},
                        {"name": "Draw", "price": d},
                        {"name": "Chelsea", "price": a},
                    ],
                }
            ],
        }

    odds = [
        {
            **event,
            "bookmakers": [
                book("pinnacle", 2.08, 3.55, 3.75),
                book("draftkings", 2.30, 3.30, 3.20),
                book("fanduel", 2.00, 4.20, 4.40),
            ],
        }
    ]

    assert fetcher(["events"], http=Http([([event], 400)])) == 0
    assert fetcher(["plan"]) == 0
    plan_out = capsys.readouterr().out
    assert "prematch" in plan_out
    assert "closing" in plan_out

    http = Http([(odds, 398)])
    assert fetcher(["due"], http=http) == 0
    assert http.paths == ["/sports/soccer_epl/odds"]
    assert "due=1" in capsys.readouterr().out

    assert arbforge(["scan"]) == 0
    scan_out = capsys.readouterr().out
    assert "ARB" in scan_out
    assert "logged new=" in scan_out

    # Same cron tick again: the prematch fetch already ran; the closing one isn't due yet.
    http2 = Http([])
    assert fetcher(["due"], http=http2) == 0
    assert http2.paths == []
    assert "due=0" in capsys.readouterr().out

    assert arbforge(["report"]) == 0
    report = next((tmp_path / "reports").glob("*.md")).read_text()
    assert "Flags today" in report
    assert "kind:arb" in report

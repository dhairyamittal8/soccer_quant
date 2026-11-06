"""End-to-end ArbForge paper pipeline on a real SQLite file, with no network.

fetch odds (fake HttpClient) → scan → log flags → fetch closing odds →
capture closing lines → fetch scores → settle → summarize → Nautilus verify.
Each stage runs with an explicit clock, so the timeline is deterministic.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from pydantic import SecretStr

from soccer_quant.arbforge import db
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.fetcher import OddsApiClient, odds_sweep, scores_sweep
from soccer_quant.arbforge.paper import capture_closing_lines, log_scan, settle_bets, summarize
from soccer_quant.arbforge.scanner import scan
from soccer_quant.data.providers.http import HttpResponse
from soccer_quant.integrations.nautilus.betting import load_ledger_bets, replay

T0 = datetime(2026, 11, 7, 9, 0, tzinfo=UTC)
KICKOFF = T0 + timedelta(hours=6)


def iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def book(key: str, home: float, draw: float, away: float, at: datetime) -> dict[str, Any]:
    return {
        "key": key,
        "title": key,
        "last_update": iso(at),
        "markets": [
            {
                "key": "h2h",
                "last_update": iso(at),
                "outcomes": [
                    {"name": "Arsenal", "price": home},
                    {"name": "Draw", "price": draw},
                    {"name": "Chelsea", "price": away},
                ],
            }
        ],
    }


def event(books: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": "evt-1",
            "sport_key": "soccer_epl",
            "commence_time": iso(KICKOFF),
            "home_team": "Arsenal",
            "away_team": "Chelsea",
            "bookmakers": books,
        }
    ]


@dataclass
class ScriptedHttp:
    responses: list[tuple[int, Any, int]]
    calls: list[str] = field(default_factory=list)

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        self.calls.append(url)
        status, body, remaining = self.responses.pop(0)
        return HttpResponse(
            status_code=status,
            content=json.dumps(body).encode(),
            headers={"x-requests-remaining": str(remaining)},
            url=f"{url}?{urlencode(dict(params or {}))}",
        )


def test_full_paper_lifecycle(tmp_path: Path) -> None:
    settings = ArbForgeSettings(db_path=tmp_path / "af.sqlite3", sports=("soccer_epl",))
    conn = db.connect(settings.db_path)

    def client(http: ScriptedHttp) -> OddsApiClient:
        return OddsApiClient(http, api_key=SecretStr("k"), min_credits_reserve=10)

    # 1. Morning sweep: a cross-book arb plus a +EV price vs Pinnacle.
    morning = event(
        [
            book("pinnacle", 2.08, 3.55, 3.75, T0),
            book("draftkings", 2.30, 3.30, 3.20, T0),
            book("fanduel", 2.00, 4.20, 4.40, T0),
            book("betmgm", 2.05, 3.40, 3.50, T0),
        ]
    )
    sweep = odds_sweep(
        client(ScriptedHttp([(200, morning, 400)])), conn, settings, clock=lambda: T0
    )
    assert sweep.summaries["soccer_epl"].quotes_inserted == 12

    # 2. Scan + log (EV method untrusted until its gate passes).
    result = scan(conn, settings, now=T0 + timedelta(minutes=1))
    assert result.arbs
    assert result.ev_bets
    logged = log_scan(conn, result, ev_trusted=False)
    assert logged.new_bets > 0

    # 3. Closing sweep 5 minutes before kickoff: prices moved toward our picks.
    close_at = KICKOFF - timedelta(minutes=5)
    closing = event(
        [
            book("pinnacle", 2.00, 3.70, 3.90, close_at),
            book("draftkings", 2.15, 3.40, 3.30, close_at),
            book("fanduel", 1.95, 3.90, 4.00, close_at),
            book("betmgm", 2.00, 3.45, 3.60, close_at),
        ]
    )
    odds_sweep(client(ScriptedHttp([(200, closing, 388)])), conn, settings, clock=lambda: close_at)
    after = KICKOFF + timedelta(minutes=2)
    assert scan(conn, settings, now=after).books == 0  # started events are never scanned
    cl = capture_closing_lines(conn, settings, now=after)
    assert cl.captured == logged.new_bets
    assert cl.missing == 0

    # 4. Scores, settle, summarize.
    scores = [
        {
            "id": "evt-1",
            "sport_key": "soccer_epl",
            "commence_time": iso(KICKOFF),
            "completed": True,
            "home_team": "Arsenal",
            "away_team": "Chelsea",
            "scores": [{"name": "Arsenal", "score": "1"}, {"name": "Chelsea", "score": "1"}],
        }
    ]
    done = KICKOFF + timedelta(hours=3)
    sc = scores_sweep(
        client(ScriptedHttp([(200, scores, 386)])), conn, settings, clock=lambda: done
    )
    assert sc.new_results == {"soccer_epl": 1}
    assert settle_bets(conn, now=done) == logged.new_bets

    summary = summarize(conn, starting_bankroll=settings.bankroll)
    assert summary.flagged == logged.new_bets
    assert summary.open_staked == 0
    assert summary.missing_closing == 0
    assert summary.clv_count == logged.new_bets
    # An arb's legs together must not lose money whatever the result.
    arb_pnl = conn.execute(
        """SELECT SUM(CAST(s.pnl AS REAL)) FROM paper_bets b
           JOIN bet_settlements s USING (bet_id) WHERE b.kind = 'arb' AND b.trusted = 1"""
    ).fetchone()[0]
    assert arb_pnl is None or arb_pnl > 0
    assert all(
        Decimal(r["stake"]) <= settings.max_stake
        for r in conn.execute("SELECT stake FROM paper_bets")
    )

    # 5. Independent Nautilus replay agrees with the ledger to the cent.
    report = replay(load_ledger_bets(conn), starting_balance=settings.bankroll)
    assert report.consistent
    assert report.pnl == summary.pnl

    # 6. Credits were tracked on every call.
    remaining = [
        r[0] for r in conn.execute("SELECT credits_remaining FROM api_fetches ORDER BY fetch_id")
    ]
    assert remaining == [400, 388, 386]

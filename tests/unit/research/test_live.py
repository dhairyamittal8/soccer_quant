"""Tests for the live board pieces that do not need the network: fixture
parsing, FPL team news, The Odds API parsing/overlay, and value bets."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
import pytest

from soccer_quant.research import live, odds_api

FIXTURES_CSV = (
    "Div,Date,Time,HomeTeam,AwayTeam,B365H,B365D,B365A,BWH,BWD,BWA,BFEH,BFED,BFEA\n"
    "E0,06/12/2026,15:00,Arsenal,Chelsea,2.10,3.50,3.60,2.30,3.40,3.40,2.06,3.55,3.80\n"
    "E0,01/12/2026,15:00,Old,Match,2.0,3.0,4.0,2.0,3.0,4.0,2.0,3.0,4.0\n"
    "SC0,06/12/2026,15:00,Celtic,Rangers,1.5,4.0,6.0,1.5,4.0,6.0,1.5,4.0,6.0\n"
)


def test_current_season_rolls_over_in_july() -> None:
    assert live.current_season(date(2026, 12, 3)) == 2026
    assert live.current_season(date(2027, 3, 1)) == 2026
    assert live.current_season(date(2027, 7, 1)) == 2027


def test_load_fixtures_keeps_upcoming_study_leagues_with_prices(tmp_path: Path) -> None:
    path = tmp_path / "fixtures.csv"
    path.write_text(FIXTURES_CSV)
    fixtures = live.load_fixtures(path, date(2026, 12, 3))
    assert list(fixtures["home"]) == ["Arsenal"]  # past match and Scottish league dropped
    row = fixtures.iloc[0]
    assert row["live_best_open_H"] == 2.30
    assert row["live_best_open_book_H"] == "BW"
    assert row[["p_bfe_open_H", "p_bfe_open_D", "p_bfe_open_A"]].sum() == pytest.approx(1.0)


def test_fpl_team_features_counts_absences() -> None:
    bootstrap = {
        "teams": [{"id": 1, "name": "Arsenal"}, {"id": 2, "name": "Man Utd"}],
        "elements": [
            {
                "team": 1,
                "status": "i",
                "chance_of_playing_next_round": 0,
                "news_added": "2026-12-01T10:00:00Z",
            },
            {
                "team": 1,
                "status": "d",
                "chance_of_playing_next_round": 50,
                "news_added": "2026-10-01T10:00:00Z",
            },
            {"team": 1, "status": "a", "chance_of_playing_next_round": None, "news_added": None},
            {
                "team": 2,
                "status": "s",
                "chance_of_playing_next_round": 0,
                "news_added": "2026-12-02T10:00:00Z",
            },
            {
                "team": 2,
                "status": "u",
                "chance_of_playing_next_round": 0,
                "news_added": "2026-12-02T10:00:00Z",
            },
        ],
    }
    features = live.fpl_team_features(bootstrap, ["Arsenal", "Man United"], date(2026, 12, 3))
    assert features.loc["Arsenal"].to_dict() == {"miss": 1.0, "q": 1.0, "susp": 0.0, "new": 1.0}
    assert features.loc["Man United"].to_dict() == {"miss": 1.0, "q": 0.0, "susp": 1.0, "new": 1.0}


def _event(home: str, away: str) -> dict[str, object]:
    def market(prices: tuple[float, float, float]) -> list[dict[str, object]]:
        names = (home, "Draw", away)
        return [
            {
                "key": "h2h",
                "outcomes": [{"name": n, "price": p} for n, p in zip(names, prices, strict=True)],
            }
        ]

    return {
        "home_team": home,
        "away_team": away,
        "commence_time": "2026-12-06T15:00:00Z",
        "bookmakers": [
            {"key": "williamhill", "title": "William Hill", "markets": market((2.2, 3.4, 3.5))},
            {"key": "pinnacle", "title": "Pinnacle", "markets": market((2.15, 3.5, 3.6))},
            {"key": "betfair_ex_uk", "title": "Betfair", "markets": market((2.4, 3.6, 3.7))},
        ],
    }


def test_odds_api_parse_keeps_exchange_separate() -> None:
    rows = odds_api.parse_events("E0", [_event("Manchester United", "Chelsea")])
    row = rows.iloc[0]
    assert row["live_best_open_H"] == 2.2  # exchange's 2.4 is not a bookmaker price
    assert row["live_best_open_book_A"] == "Pinnacle"
    assert row["bfe_open_H"] == 2.4
    assert row["ps_open_D"] == 3.5


def test_odds_api_fetch_and_overlay(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["apiKey"] == "k"
        return httpx.Response(200, json=[_event("Manchester United", "Chelsea")])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    odds = odds_api.fetch("k", ["E0"], client=client)
    history = pd.DataFrame(
        {
            "league": "E0",
            "season": 2026,
            "home": ["Man United", "Chelsea"],
            "away": ["Chelsea", "Man United"],
        }
    )
    board = odds_api.overlay(pd.DataFrame(), odds, history)
    assert list(board["home"]) == ["Man United"]
    assert board["p_bfe_open_H"].iloc[0] == pytest.approx(
        (1 / 2.4) / (1 / 2.4 + 1 / 3.6 + 1 / 3.7), abs=0.02
    )


def test_odds_api_key_is_optional(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(odds_api.KEY_VARIABLE, raising=False)
    assert odds_api.fetch_from_env(tmp_path / ".env") is None
    (tmp_path / ".env").write_text(f"{odds_api.KEY_VARIABLE}=abc\n")
    assert odds_api.read_key(tmp_path / ".env") == "abc"


def test_value_bets_flag_soft_prices_above_fair() -> None:
    board = pd.DataFrame(
        {
            "date": pd.to_datetime(["2026-12-06", "2026-12-06"]),
            "league": "E0",
            "season": 2026,
            "home": ["Arsenal", "Leeds"],
            "away": ["Chelsea", "Wolves"],
            "result": None,
            "fair_H": [0.50, 0.40],
            "fair_D": [0.27, 0.30],
            "fair_A": [0.23, 0.30],
            "live_best_open_H": [2.20, 2.40],  # 0.50 * 2.20 = 1.10 -> +10% edge
            "live_best_open_D": [3.50, 3.20],
            "live_best_open_A": [4.00, 3.20],
            "bfe_open_H": [2.00, 2.45],
            "bfe_open_D": [3.60, 3.30],
            "bfe_open_A": [4.30, 3.30],
        }
    )
    for o in "HDA":
        board[f"live_best_open_book_{o}"] = "WH"
    bets = live._value_bets(board)
    assert list(bets["home"]) == ["Arsenal"]
    assert bets["selection"].iloc[0] == "H"
    assert 0 < bets["stake"].iloc[0] <= 20.0
    assert np.isnan(bets["clv"].iloc[0])

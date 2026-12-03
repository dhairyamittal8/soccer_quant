"""Real-time odds from The Odds API (https://the-odds-api.com), optional.

football-data.co.uk's `fixtures.csv` is refreshed a few times a week. For
prices that are minutes old instead of days, add a free key from The Odds API
to `.env` as `SOCCER_QUANT_ODDS_API_KEY`; `research.live` then overlays these
prices on the board automatically.

Cost: one request per league per region costs one credit. The default
(10 leagues x regions "uk,eu") costs 20 credits per refresh, so the free
500 credits a month cover about 25 refreshes: one a day around matchdays.
The "uk" region carries Betfair Exchange (our sharp reference); "eu" adds
Pinnacle.
"""

from __future__ import annotations

import difflib
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd

from soccer_quant.research import football_data

BASE_URL = "https://api.the-odds-api.com/v4/sports"
KEY_VARIABLE = "SOCCER_QUANT_ODDS_API_KEY"
SPORT_KEYS: dict[str, str] = {
    "E0": "soccer_epl",
    "E1": "soccer_efl_champ",
    "SP1": "soccer_spain_la_liga",
    "SP2": "soccer_spain_segunda_division",
    "D1": "soccer_germany_bundesliga",
    "D2": "soccer_germany_bundesliga2",
    "I1": "soccer_italy_serie_a",
    "I2": "soccer_italy_serie_b",
    "F1": "soccer_france_ligue_one",
    "F2": "soccer_france_ligue_two",
}
EXCHANGE_PREFIX = "betfair_ex"
SHARP_BOOK = "pinnacle"


def read_key(env_path: Path) -> str | None:
    key = os.environ.get(KEY_VARIABLE)
    if not key and env_path.exists():
        for line in env_path.read_text().splitlines():
            if line.startswith(f"{KEY_VARIABLE}="):
                key = line.split("=", 1)[1].strip()
    return key or None


def parse_events(league: str, events: Iterable[dict[str, Any]]) -> pd.DataFrame:
    """One row per event: best bookmaker price per outcome (exchanges
    excluded, since their prices carry commission), plus Betfair Exchange's
    and Pinnacle's prices as sharp references."""
    rows = []
    for event in events:
        home, away = event["home_team"], event["away_team"]
        names = {home: "H", "Draw": "D", away: "A"}
        best: dict[str, tuple[float, str]] = {}
        exchange: dict[str, float] = {}
        sharp: dict[str, float] = {}
        for book in event.get("bookmakers", []):
            for market in book.get("markets", []):
                if market.get("key") != "h2h":
                    continue
                for outcome in market.get("outcomes", []):
                    side = names.get(outcome["name"])
                    if side is None:
                        continue
                    price = float(outcome["price"])
                    if book["key"].startswith(EXCHANGE_PREFIX):
                        exchange[side] = max(price, exchange.get(side, 0.0))
                        continue
                    if book["key"] == SHARP_BOOK:
                        sharp[side] = price
                    if price > best.get(side, (0.0, ""))[0]:
                        best[side] = (price, book["title"])
        row: dict[str, Any] = {
            "league": league,
            "date": pd.Timestamp(event["commence_time"]).tz_convert(None).normalize(),
            "api_home": home,
            "api_away": away,
        }
        for side in "HDA":
            row[f"live_best_open_{side}"] = best.get(side, (np.nan, None))[0]
            row[f"live_best_open_book_{side}"] = best.get(side, (np.nan, None))[1]
            row[f"bfe_open_{side}"] = exchange.get(side, np.nan)
            row[f"ps_open_{side}"] = sharp.get(side, np.nan)
        rows.append(row)
    return pd.DataFrame(rows)


def fetch(
    key: str,
    leagues: Iterable[str] = SPORT_KEYS,
    *,
    regions: str = "uk,eu",
    client: httpx.Client | None = None,
) -> pd.DataFrame:
    owned = client is None
    http = client or httpx.Client(timeout=60.0)
    frames = []
    try:
        for league in leagues:
            response = http.get(
                f"{BASE_URL}/{SPORT_KEYS[league]}/odds",
                params={
                    "apiKey": key,
                    "regions": regions,
                    "markets": "h2h",
                    "oddsFormat": "decimal",
                },
            )
            response.raise_for_status()
            frames.append(parse_events(league, response.json()))
    finally:
        if owned:
            http.close()
    frames = [f for f in frames if not f.empty]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def fetch_from_env(env_path: Path) -> pd.DataFrame | None:
    key = read_key(env_path)
    if key is None:
        return None
    try:
        return fetch(key)
    except httpx.HTTPError as error:
        print(f"The Odds API unavailable ({error}); using fixtures.csv prices only.")
        return None


def _match_name(name: str, candidates: list[str]) -> str | None:
    if name in candidates:
        return name
    lowered = {c.lower(): c for c in candidates}
    hit = difflib.get_close_matches(name.lower(), list(lowered), n=1, cutoff=0.55)
    if hit:
        return lowered[hit[0]]
    # "Manchester United" vs "Man United": compare on first word + last word.
    words = name.split()
    for candidate in candidates:
        if words and candidate.split()[-1:] == words[-1:] and candidate[:3] == name[:3]:
            return candidate
    return None


def overlay(fixtures: pd.DataFrame, odds: pd.DataFrame, history: pd.DataFrame) -> pd.DataFrame:
    """Replace fixtures.csv prices with real-time ones where the match is in
    both, and add matches only The Odds API lists."""
    season_teams = {
        league: sorted(set(group["home"]) | set(group["away"]))
        for league, group in history[history["season"] == history["season"].max()].groupby("league")
    }
    odds = odds.copy()
    odds["home"] = [
        _match_name(h, season_teams.get(lg, []))
        for lg, h in zip(odds["league"], odds["api_home"], strict=True)
    ]
    odds["away"] = [
        _match_name(a, season_teams.get(lg, []))
        for lg, a in zip(odds["league"], odds["api_away"], strict=True)
    ]
    odds = odds.dropna(subset=["home", "away"])
    price_cols = [
        c for c in odds.columns if c.startswith(("live_best_open", "bfe_open", "ps_open"))
    ]
    base = (
        fixtures.copy()
        if not fixtures.empty
        else pd.DataFrame(columns=["league", "home", "away", "date"])
    )
    keyed = base.set_index(["league", "home", "away"]) if not base.empty else None
    extra = []
    for record in odds.to_dict(orient="records"):
        league, home, away = str(record["league"]), str(record["home"]), str(record["away"])
        key = (league, home, away)
        values = {c: record[c] for c in price_cols}
        if keyed is not None and key in keyed.index:
            mask = (base["league"] == league) & (base["home"] == home) & (base["away"] == away)
            for column, value in values.items():
                if pd.notna(value):
                    base.loc[mask, column] = value
        else:
            extra.append(
                {
                    "league": league,
                    "tier": football_data.LEAGUE_BY_CODE[league].tier,
                    "season": int(history["season"].max()),
                    "date": record["date"],
                    "home": home,
                    "away": away,
                    **values,
                }
            )
    combined = pd.concat([base, pd.DataFrame(extra)], ignore_index=True) if extra else base
    for side in "HDA":
        for column in (f"bfe_close_{side}", f"ps_close_{side}"):
            if column not in combined:
                combined[column] = np.nan
    for column in ("ps_open_over", "ps_open_under", "ps_close_over", "ps_close_under"):
        if column not in combined:
            combined[column] = np.nan
    return football_data.add_fair_probabilities(combined)

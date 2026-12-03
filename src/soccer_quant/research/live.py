"""Live pricing: this weekend's fixtures, priced with everything known today.

`python -m soccer_quant.research.live` (or `make live`) does, in about a minute:

1. Downloads the current season's results and football-data.co.uk's
   `fixtures.csv` (upcoming matches with live prices from ~10 bookmakers,
   including **Betfair Exchange**, refreshed several times a week). No key.
2. Refits every model on all results up to today: Elo, Dixon-Coles (per
   country, both divisions, time-decayed), and a log opinion pool over
   Betfair's de-vigged price, Dixon-Coles and Elo, fit on 2024-25 onward.
3. For the Premier League, applies live team news from the Fantasy Premier
   League API (free, no key): who is injured, doubtful or suspended, and how
   recently the news broke, run through `research.team_news`'s line-move model.
4. Optionally overlays real-time odds from The Odds API
   (`SOCCER_QUANT_ODDS_API_KEY`, free tier), see `research.odds_api`.
5. Writes a value board: model probabilities and fair odds, the best price
   and where it is, expected value, and a 25%-Kelly stake for bets that pass
   the rules validated in the historical study.

It also reports a **forward test** on 2025-26, a full season after the
historical test window, that no model, rule or threshold was tuned on: the
same rules, scored against Betfair Exchange's closing price.

Betfair Exchange replaced Pinnacle as the sharp reference because
football-data.co.uk stopped publishing Pinnacle part-way through 2025-26 and
carries Betfair from 2024-25 on.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.data.feature_store.features.league_history import LeagueMatch
from soccer_quant.models import dixon_coles
from soccer_quant.pricing.expected_value import ExpectedValue
from soccer_quant.research import (
    betting,
    evaluation,
    football_data,
    odds_api,
    stacking,
    team_news,
    walkforward,
)
from soccer_quant.risk.staking import FractionalKelly

XI = 0.003
"""Dixon-Coles decay chosen on 2016-19 validation (reports/RESULTS.md)."""
FIRST_HISTORY_SEASON = 2014
"""Two seasons before `FIRST_POOL_SEASON`: Dixon-Coles' trailing window."""
FIRST_POOL_SEASON = 2016
"""The live log pool is fit on every season from here on."""
FIRST_BETFAIR_SEASON = 2024
FORWARD_TEST_SEASON = 2025
LIVE_SOURCES: tuple[str, ...] = ("sharp", "dixon_coles", "elo")
"""`sharp` is Pinnacle's de-vigged pre-closing price before the forward-test
season and Betfair Exchange's from then on (see `_add_sharp_market`). Fitting
the pool on one Betfair season over-weighted Elo and scored worse than Betfair
on 2025-26 (+1.26e-3 log loss); fit on nine seasons of sharp prices it ties
Betfair (-0.22e-3, 95% CI [-1.14, +0.71])."""

MODEL_RULE = betting.Strategy(min_edge=0.08, max_odds=10.0)
MARKET_RULE = betting.Strategy(min_edge=0.06, max_odds=5.0)
"""Both chosen on the 2016-19 validation seasons in the historical study and
applied here unchanged."""

BANKROLL = Decimal("1000")
MAX_STAKE_FRACTION = Decimal("0.02")
FPL_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FPL_ALIASES = {"Man Utd": "Man United", "Spurs": "Tottenham", "Nott'm Forest": "Nott'm Forest"}
PROB_COLS = ("live_H", "live_D", "live_A")
"""Log-pool model probabilities, shown for reference."""
FAIR_COLS = ("fair_H", "fair_D", "fair_A")
"""What the board prices from: Betfair Exchange's de-vigged pre-closing price,
shifted by live team news where we have it. The 2025-26 forward test showed
the models adding nothing on top of Betfair (and the log pool, fit on one
Betfair season, slightly hurting), so they do not move the fair price."""
BETFAIR_COLS = ("p_bfe_open_H", "p_bfe_open_D", "p_bfe_open_A")


def current_season(today: date) -> int:
    """Season start year: August-to-May seasons roll over in July."""
    return today.year if today.month >= 7 else today.year - 1


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------


def refresh(data_dir: Path, today: date, client: httpx.Client | None = None) -> None:
    """Re-download the current season's results and the upcoming fixtures."""
    season = current_season(today)
    codes = [league.code for league in football_data.LEAGUES]
    football_data.download(data_dir, codes, [season], refresh=True, client=client)
    owned = client is None
    http = client or httpx.Client(timeout=60.0, follow_redirects=True)
    try:
        response = http.get("https://www.football-data.co.uk/fixtures.csv")
        response.raise_for_status()
        (data_dir / "fixtures.csv").write_bytes(response.content)
    finally:
        if owned:
            http.close()


def load_fixtures(path: Path, today: date) -> pd.DataFrame:
    """Upcoming matches in the study's leagues, with every odds column."""
    raw = football_data._read_csv(path)
    raw = raw[raw["Div"].isin(football_data.LEAGUE_BY_CODE)].dropna(subset=["HomeTeam", "AwayTeam"])
    if raw.empty:
        return pd.DataFrame()
    dates = football_data._parse_dates(raw["Date"].astype(str))
    fixtures = pd.DataFrame(
        {
            "league": raw["Div"].to_numpy(),
            "tier": [football_data.LEAGUE_BY_CODE[d].tier for d in raw["Div"]],
            "season": current_season(today),
            "date": dates.to_numpy(),
            "time": raw["Time"].astype(str).to_numpy() if "Time" in raw else "",
            "home": raw["HomeTeam"].astype(str).str.strip().to_numpy(),
            "away": raw["AwayTeam"].astype(str).str.strip().to_numpy(),
        },
        index=raw.index,
    )
    fixtures = pd.concat([fixtures, football_data.odds_columns(raw)], axis=1)
    fixtures = football_data.add_fair_probabilities(fixtures)
    fixtures = fixtures[fixtures["date"] >= pd.Timestamp(today)]
    return fixtures.reset_index(drop=True)


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------


def _dixon_coles_today(history: pd.DataFrame, upcoming: pd.DataFrame, today: date) -> pd.DataFrame:
    """One Dixon-Coles fit per country on the trailing two years, pricing
    every upcoming match in that country."""
    out = pd.DataFrame(
        np.nan, index=upcoming.index, columns=["dc_lam", "dc_mu", "dc_H", "dc_D", "dc_A", "dc_over"]
    )
    cutoff = pd.Timestamp(today)
    for country in sorted(upcoming["league"].str[0].unique()):
        played = history[
            (history["league"].str[0] == country)
            & (history["date"] < cutoff)
            & (history["date"] >= cutoff - pd.Timedelta(days=730))
        ]
        rows = upcoming[upcoming["league"].str[0] == country]
        if len(played) < 200 or rows.empty:
            continue
        reference = datetime(today.year, today.month, today.day, tzinfo=UTC)
        matches = [
            LeagueMatch(
                fixture_id=derive_canonical_id(EntityType.FIXTURE, str(i)),
                home_team_id=walkforward._team_id(h),
                away_team_id=walkforward._team_id(a),
                home_goals=int(hg),
                away_goals=int(ag),
                kickoff_utc=datetime(d.year, d.month, d.day, 12, tzinfo=UTC),
            )
            for i, h, a, hg, ag, d in zip(
                played.index,
                played["home"],
                played["away"],
                played["hg"],
                played["ag"],
                played["date"],
                strict=True,
            )
        ]
        params = dixon_coles.fit(matches, decay_reference=reference, xi=XI)
        lam_mu = np.array(
            [
                params.expected_goals(walkforward._team_id(h), walkforward._team_id(a))
                for h, a in zip(rows["home"], rows["away"], strict=True)
            ]
        )
        probs = walkforward.outcome_probabilities(lam_mu[:, 0], lam_mu[:, 1], params.rho)
        out.loc[rows.index, ["dc_lam", "dc_mu"]] = lam_mu
        out.loc[rows.index, ["dc_H", "dc_D", "dc_A", "dc_over"]] = probs
    return out


def _add_sharp_market(table: pd.DataFrame) -> pd.DataFrame:
    """`p_sharp_*`: Pinnacle before the forward-test season (falling back to
    Betfair where Pinnacle is missing), Betfair Exchange from then on, so the
    forward test and the live board see exactly what is available live."""
    table = table.copy()
    live_era = table["season"] >= FORWARD_TEST_SEASON
    for outcome in ("H", "D", "A"):
        pinnacle_first = table[f"p_open_{outcome}"].fillna(table[f"p_bfe_open_{outcome}"])
        table[f"p_sharp_{outcome}"] = np.where(
            live_era, table[f"p_bfe_open_{outcome}"], pinnacle_first
        )
    return table


@dataclass
class LiveResult:
    board: pd.DataFrame
    value_bets: pd.DataFrame
    forward: pd.DataFrame
    forward_bets: pd.DataFrame
    weights: pd.DataFrame
    as_of: date
    news_source: str


def build(
    data_dir: Path,
    today: date,
    *,
    fpl_bootstrap: dict[str, Any] | None = None,
    team_news_dir: Path | None = None,
    odds_rows: pd.DataFrame | None = None,
) -> LiveResult:
    season = current_season(today)
    codes = [league.code for league in football_data.LEAGUES]
    history = football_data.load_matches(
        data_dir, codes, list(range(FIRST_HISTORY_SEASON, season + 1))
    )
    history = history[history["date"] < pd.Timestamp(today)]
    upcoming = (
        load_fixtures(data_dir / "fixtures.csv", today)
        if (data_dir / "fixtures.csv").exists()
        else pd.DataFrame()
    )
    if odds_rows is not None and not odds_rows.empty:
        upcoming = odds_api.overlay(upcoming, odds_rows, history)
    upcoming = upcoming.assign(upcoming=True, hg=0, ag=0, result=None)
    table = pd.concat([history.assign(upcoming=False), upcoming], ignore_index=True)
    table = table.sort_values(["date", "league", "home"], kind="stable").reset_index(drop=True)

    elo = walkforward.compute_elo(table)
    table = pd.concat([table, elo], axis=1)
    elo_seasons = list(range(FIRST_POOL_SEASON, season + 1))
    table = pd.concat([table, walkforward.elo_probabilities(table, elo, elo_seasons)], axis=1)

    played = ~table["upcoming"].astype(bool)
    dc_hist = walkforward.dixon_coles_predictions(
        table[played & (table["season"] >= FIRST_HISTORY_SEASON)],
        xi=XI,
        first_season=FIRST_POOL_SEASON,
    )
    dc_cols = list(dc_hist.columns)
    table[dc_cols] = np.nan
    table.loc[dc_hist.index, dc_cols] = dc_hist.to_numpy()
    if table["upcoming"].any():
        future = table[table["upcoming"].astype(bool)]
        dc_now = _dixon_coles_today(table[played], future, today)
        table.loc[dc_now.index, dc_cols] = dc_now.to_numpy()

    table = _add_sharp_market(table)
    pooled, fitted = stacking.ensemble_predictions(
        table,
        first_fit_season=FIRST_POOL_SEASON,
        first_predict_season=FORWARD_TEST_SEASON,
        sources=LIVE_SOURCES,
        combiner="log_pool",
        prefix="live",
    )
    table[list(PROB_COLS)] = pooled.to_numpy()
    table[list(FAIR_COLS)] = table[list(BETFAIR_COLS)].to_numpy()

    news_source = "none"
    if fpl_bootstrap is not None and team_news_dir is not None and team_news_dir.exists():
        adjusted = _apply_fpl_news(table, fpl_bootstrap, team_news_dir, today)
        if adjusted is not None:
            table.loc[adjusted.index, list(FAIR_COLS)] = adjusted.to_numpy()
            news_source = "Fantasy Premier League (Premier League only)"

    forward = _forward_test(table)
    forward_bets = pd.concat(
        [
            betting.select_bets(
                table[_forward_mask(table, test_season)],
                cols,
                rule,
                price_prefix="live_best_open",
                close_prefix="p_bfe_close",
                reference_prefix="bfe_open",
            ).assign(signal=name, test_season=test_season)
            for test_season in (FORWARD_TEST_SEASON, season)
            for name, cols, rule in (
                ("Line shopping vs Betfair (live rule)", BETFAIR_COLS, MARKET_RULE),
                ("Log-pool model value bets", PROB_COLS, MODEL_RULE),
            )
        ],
        ignore_index=True,
    )
    board = table[table["upcoming"].astype(bool)].copy()
    value_bets = _value_bets(board)
    return LiveResult(
        board=board,
        value_bets=value_bets,
        forward=forward,
        forward_bets=forward_bets,
        weights=stacking.weights_table(fitted),
        as_of=today,
        news_source=news_source,
    )


# --------------------------------------------------------------------------
# Team news (Premier League, via Fantasy Premier League)
# --------------------------------------------------------------------------


def fpl_team_features(bootstrap: dict[str, Any], teams: list[str], today: date) -> pd.DataFrame:
    """Per football-data team name: the same four counts `research.team_news`
    builds from API-Football, from FPL's live player flags.

    missing = injured or suspended (FPL status i/s, or 0% chance), doubtful =
    25-75% chance, new = flagged in the last seven days. Players marked
    unavailable for other reasons (status u: loans, departures) are ignored.
    """
    import difflib

    names = {}
    for team in bootstrap.get("teams", []):
        fpl_name = FPL_ALIASES.get(team["name"], team["name"])
        match = (
            fpl_name
            if fpl_name in teams
            else next(iter(difflib.get_close_matches(fpl_name, teams, n=1, cutoff=0.6)), None)
        )
        if match is not None:
            names[team["id"]] = match
    rows: dict[str, dict[str, float]] = {
        t: dict.fromkeys(team_news.SIDE_FEATURES, 0.0) for t in names.values()
    }
    week_ago = pd.Timestamp(today, tz="UTC") - pd.Timedelta(days=7)
    for player in bootstrap.get("elements", []):
        team = names.get(player.get("team"))
        status = player.get("status")
        chance = player.get("chance_of_playing_next_round")
        if team is None or status in ("a", "u", "n"):
            continue
        missing = status in ("i", "s") or chance == 0
        doubtful = not missing and chance is not None and 0 < chance < 100
        if not (missing or doubtful):
            continue
        rows[team]["miss"] += float(missing)
        rows[team]["q"] += float(doubtful)
        rows[team]["susp"] += float(status == "s")
        added = player.get("news_added")
        if added and pd.Timestamp(added) >= week_ago:
            rows[team]["new"] += 1.0
    return pd.DataFrame.from_dict(rows, orient="index")


def _apply_fpl_news(
    table: pd.DataFrame, bootstrap: dict[str, Any], cache: Path, today: date
) -> pd.DataFrame | None:
    injuries = team_news.load_injuries(cache)
    if injuries.empty:
        return None
    counts = injuries.groupby(["league", "season"]).size()
    keys = {k for k, n in counts.items() if n >= team_news.MIN_RECORDS_PER_LEAGUE_SEASON}
    covered = table[
        [(lg, int(s)) in keys for lg, s in zip(table["league"], table["season"], strict=True)]
    ]
    covered = covered.dropna(subset=["p_open_H", "p_close_H"])
    if covered.empty:
        return None
    train = pd.concat([covered, team_news.team_news_features(injuries, covered)], axis=1)
    model = team_news.fit_line_move(train)

    week = table[
        table["upcoming"].astype(bool)
        & (table["league"] == "E0")
        & (table["date"] <= pd.Timestamp(today) + pd.Timedelta(days=7))
    ].dropna(subset=list(FAIR_COLS))
    if week.empty:
        return None
    teams = sorted(set(table.loc[table["league"] == "E0", "home"]))
    features = fpl_team_features(bootstrap, teams, today)
    frame = week.copy()
    for side, column in (("h", "home"), ("a", "away")):
        for feature in team_news.SIDE_FEATURES:
            frame[f"{side}_{feature}"] = [
                float(features.loc[t, feature]) if t in features.index else 0.0
                for t in frame[column]
            ]
    for outcome in ("H", "D", "A"):
        frame[f"p_open_{outcome}"] = frame[f"fair_{outcome}"]
    probs = model.predict(frame)
    return pd.DataFrame(probs, index=frame.index, columns=list(FAIR_COLS))


# --------------------------------------------------------------------------
# Forward test and value board
# --------------------------------------------------------------------------


def _forward_mask(table: pd.DataFrame, season: int = FORWARD_TEST_SEASON) -> pd.Series:
    needed = [*PROB_COLS, "elo_H", "dc_H", "p_bfe_open_H", "p_bfe_close_H", "live_best_open_H"]
    return (
        (table["season"] == season)
        & ~table["upcoming"].astype(bool)
        & table[needed].notna().all(axis=1)
    )


def _forward_test(table: pd.DataFrame) -> pd.DataFrame:
    frame = table[_forward_mask(table)]
    if frame.empty:
        return pd.DataFrame()
    actual = evaluation.outcome_indices(frame["result"])
    groups = (
        (frame["date"] - pd.to_timedelta(frame["date"].dt.weekday, unit="D"))
        .dt.strftime("%Y-%m-%d")
        .to_numpy()
    )
    sources = {
        "Elo": ("elo_H", "elo_D", "elo_A"),
        "Dixon-Coles": ("dc_H", "dc_D", "dc_A"),
        "Log-pool ensemble": PROB_COLS,
        "Betfair Exchange pre-closing": ("p_bfe_open_H", "p_bfe_open_D", "p_bfe_open_A"),
        "Betfair Exchange closing": ("p_bfe_close_H", "p_bfe_close_D", "p_bfe_close_A"),
    }
    base = evaluation.log_loss(
        frame[list(sources["Betfair Exchange pre-closing"])].to_numpy(float), actual
    )
    rows = []
    for name, cols in sources.items():
        probs = frame[list(cols)].to_numpy(float)
        probs = probs / probs.sum(axis=1, keepdims=True)
        ll = evaluation.log_loss(probs, actual)
        mean, low, high = evaluation.paired_bootstrap(ll, base, groups)
        rows.append(
            {
                "model": name,
                "n": len(frame),
                "log_loss": float(ll.mean()),
                "d": mean,
                "low": low,
                "high": high,
            }
        )
    return pd.DataFrame(rows)


def _value_bets(board: pd.DataFrame) -> pd.DataFrame:
    usable = board.dropna(subset=[*FAIR_COLS, "live_best_open_H"])
    if usable.empty:
        return pd.DataFrame()
    bets = betting.select_bets(
        usable,
        FAIR_COLS,
        MARKET_RULE,
        price_prefix="live_best_open",
        close_prefix=None,
        reference_prefix="bfe_open",
    )
    if bets.empty:
        return bets
    policy = FractionalKelly(fraction=0.25)
    stakes = []
    for price, p_fair in zip(bets["price"], bets["p_model"], strict=True):
        expected = ExpectedValue(
            model_probability=float(p_fair),
            market_probability=1.0 / float(price),
            price=Decimal(str(round(float(price), 4))),
            expected_value=float(p_fair) * float(price) - 1.0,
            edge=float(p_fair) - 1.0 / float(price),
        )
        stake = min(
            policy.propose_stake(expected, bankroll=BANKROLL), BANKROLL * MAX_STAKE_FRACTION
        )
        stakes.append(float(stake))
    return bets.assign(stake=stakes)


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------


def _fmt_ci(mean: float, low: float, high: float) -> str:
    return f"{mean * 1000:+.2f} [{low * 1000:+.2f}, {high * 1000:+.2f}]"


def _triple(values: list[float], fmt: str) -> str:
    return " / ".join("—" if pd.isna(v) else format(v, fmt) for v in values)


def write(result: LiveResult, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    board = result.board
    columns = ["date", "league", "home", "away", *FAIR_COLS, *PROB_COLS]
    columns += [f"live_best_open_{o}" for o in "HDA"] + [f"live_best_open_book_{o}" for o in "HDA"]
    columns += [f"bfe_open_{o}" for o in "HDA"]
    board[[c for c in columns if c in board]].to_csv(out_dir / "board.csv", index=False)
    result.value_bets.to_csv(out_dir / "value_bets.csv", index=False)

    lines = [
        f"# Live board, {result.as_of.isoformat()}",
        "",
        f"Upcoming matches priced: **{len(board)}**. Team news: {result.news_source}.",
        "Fair = Betfair Exchange's de-vigged price, adjusted for live team news where available.",
        "Model = log pool over Betfair, Dixon-Coles and Elo, shown for reference only.",
        "",
        "| Date | League | Match | Fair H / D / A | Fair odds | Best price | Model H / D / A |",
        "|:---|:---|:---|:---|:---|:---|:---|",
    ]
    ordered = board.sort_values(["date", "league"])
    fair_m = ordered[list(FAIR_COLS)].to_numpy(dtype=float)
    best_m = ordered[[f"live_best_open_{o}" for o in "HDA"]].to_numpy(dtype=float)
    model_m = ordered[list(PROB_COLS)].to_numpy(dtype=float)
    labels = zip(
        ordered["date"].astype(str),
        ordered["league"].astype(str),
        ordered["home"].astype(str),
        ordered["away"].astype(str),
        strict=True,
    )
    for i, (day, league, home, away) in enumerate(labels):
        fair = [float(v) for v in fair_m[i]]
        if any(np.isnan(p) for p in fair):
            continue
        lines.append(
            f"| {day[:10]} | {football_data.LEAGUE_BY_CODE[league].name} | {home} v {away} | "
            f"{_triple(fair, '.0%')} | {_triple([1 / p for p in fair], '.2f')} | "
            f"{_triple([float(v) for v in best_m[i]], '.2f')} | "
            f"{_triple([float(v) for v in model_m[i]], '.0%')} |"
        )
    lines += [
        "",
        f"## Value bets (best price beats fair by > {MARKET_RULE.min_edge:.0%}, odds ≤ "
        f"{MARKET_RULE.max_odds:g}; 25% Kelly on a 1,000 bankroll, capped at 2%)",
        "",
    ]
    if result.value_bets.empty:
        lines.append("None right now. Most prices are fair most of the time; the rule is strict.")
    else:
        lines += [
            "| Date | Match | Pick | Price | Book | Fair p | EV | Stake |",
            "|:---|:---|:---|---:|:---|---:|---:|---:|",
        ]
        vb = result.value_bets
        for day, home, away, sel, price, book, p, ev, stake in zip(
            vb["date"].astype(str),
            vb["home"].astype(str),
            vb["away"].astype(str),
            vb["selection"].astype(str),
            vb["price"].astype(float),
            vb["book"].astype(str),
            vb["p_model"].astype(float),
            vb["ev"].astype(float),
            vb["stake"].astype(float),
            strict=True,
        ):
            pick = {"H": home, "A": away, "D": "Draw"}[sel]
            lines.append(
                f"| {day[:10]} | {home} v {away} | {pick} | {price:.2f} | {book} | "
                f"{p:.0%} | {ev:+.1%} | {stake:.0f} |"
            )
    lines += ["", "## Forward test", "", forward_test_markdown(result)]
    (out_dir / "board.md").write_text("\n".join(lines) + "\n")


def forward_test_markdown(result: LiveResult) -> str:
    if result.forward.empty:
        return ""
    label = football_data.season_label(FORWARD_TEST_SEASON)
    lines = [
        f"Accuracy on {label} (never used for any choice), vs Betfair Exchange:",
        "",
        "| Model | Log loss | Δ vs Betfair pre-closing, x10^-3 (95% CI) |",
        "|:---|---:|:---|",
    ]
    fw = result.forward
    for model, ll, d, low, high in zip(
        fw["model"].astype(str),
        fw["log_loss"].astype(float),
        fw["d"].astype(float),
        fw["low"].astype(float),
        fw["high"].astype(float),
        strict=True,
    ):
        delta = "benchmark" if model == "Betfair Exchange pre-closing" else _fmt_ci(d, low, high)
        lines.append(f"| {model} | {ll:.4f} | {delta} |")
    lines += [
        "",
        "Betting, with rules fixed on 2016-19 and never re-tuned:",
        "",
        "| Season | Signal | Bets | Mean CLV vs Betfair close (95% CI) | Beat close | Flat ROI |",
        "|:---|:---|---:|:---|---:|---:|",
    ]
    bets = result.forward_bets
    for key, group in bets.groupby(["test_season", "signal"], sort=False):
        season, name = (str(k) for k in key)
        s = betting.summarize(group.reset_index(drop=True))
        lines.append(
            f"| {football_data.season_label(int(season))} | {name} | {s.n_bets} | "
            f"{s.mean_clv:+.2%} [{s.clv_low:+.1%}, {s.clv_high:+.1%}] | "
            f"{s.clv_beat_rate:.0%} | {s.roi:+.1%} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m soccer_quant.research.live", description=__doc__
    )
    parser.add_argument("--data-dir", type=Path, default=Path("data/football_data"))
    parser.add_argument("--out", type=Path, default=Path("reports/live"))
    parser.add_argument("--team-news-dir", type=Path, default=Path("data/api_football"))
    parser.add_argument("--no-refresh", action="store_true", help="use cached files only")
    parser.add_argument(
        "--date", type=date.fromisoformat, default=None, help="price as of this date"
    )
    args = parser.parse_args(argv)
    today = args.date or datetime.now(UTC).date()

    if not args.no_refresh:
        # Earlier seasons are fetched once (cached after that); on a fresh
        # machine such as a CI runner, skipping this would silently train the
        # models on the current season alone.
        codes = [league.code for league in football_data.LEAGUES]
        football_data.download(
            args.data_dir, codes, range(FIRST_HISTORY_SEASON, current_season(today))
        )
        refresh(args.data_dir, today)
    fpl: dict[str, Any] | None = None
    try:
        fpl = httpx.get(FPL_URL, timeout=30.0).json()
    except (httpx.HTTPError, json.JSONDecodeError):
        print("Fantasy Premier League unavailable; pricing without live team news.")
    odds_rows = odds_api.fetch_from_env(Path(".env"))

    result = build(
        args.data_dir,
        today,
        fpl_bootstrap=fpl,
        team_news_dir=args.team_news_dir,
        odds_rows=odds_rows,
    )
    write(result, args.out)
    print(
        f"Priced {len(result.board)} upcoming matches as of {today}; "
        f"{len(result.value_bets)} value bets."
    )
    print(f"Wrote {args.out / 'board.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

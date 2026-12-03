"""Walk-forward base-model predictions: every number here for a match is
computed using only matches that kicked off strictly before it.

Three base signals, each produced the way it would have been in real time:

- **Elo** -- a goal-difference-weighted Elo updated match by match, carried
  across seasons and divisions (promoted/relegated teams inherit the rating
  of the teams they replaced), mapped to 1X2 probabilities by the
  platform's own ordinal-logit `models.elo_baseline`, refit once per season
  on prior seasons only.
- **Dixon-Coles** -- the platform's `models.dixon_coles`, refit every week
  per country on the trailing two years of *both* divisions. Fitting the two
  tiers jointly is what gives a newly promoted side a real strength estimate
  on its first top-flight weekend, instead of the "league average" fallback
  an unseen team otherwise gets.
- **Form** -- exponentially-weighted rolling goals, shots and shots-on-target
  for/against and rest days; inputs to the gradient-boosting layer.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from scipy.stats import poisson

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.data.feature_store.features.league_history import LeagueMatch
from soccer_quant.models import dixon_coles
from soccer_quant.models import elo_baseline as elo_baseline_model

_SELECTION = {
    "H": MatchWinnerSelection.HOME,
    "D": MatchWinnerSelection.DRAW,
    "A": MatchWinnerSelection.AWAY,
}

# --------------------------------------------------------------------------
# Elo
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EloConfig:
    k: float = 20.0
    home_advantage: float = 60.0
    season_regression: float = 0.2
    """Fraction of each rating pulled back to its league mean between seasons."""
    initial: float = 1500.0


def _goal_multiplier(goal_difference: int) -> float:
    gd = abs(goal_difference)
    if gd <= 1:
        return 1.0
    if gd == 2:
        return 1.5
    return (11.0 + gd) / 8.0


def compute_elo(matches: pd.DataFrame, config: EloConfig | None = None) -> pd.DataFrame:
    """Pre-match Elo ratings for every row of `matches` (sorted by date).

    Returns `elo_home`, `elo_away` and `elo_diff` (home minus away, *before*
    home advantage -- `models.elo_baseline`'s thresholds learn that part).
    """
    cfg = config or EloConfig()
    ratings: dict[str, float] = {}
    team_league: dict[str, str] = {}
    out_home = np.empty(len(matches))
    out_away = np.empty(len(matches))
    current_season: int | None = None

    for season, season_frame in matches.groupby("season", sort=True):
        season_year = int(str(season))
        if current_season is not None:
            _roll_season(ratings, team_league, season_frame, cfg)
        current_season = season_year
        for i, row in zip(
            season_frame.index,
            season_frame[["home", "away", "hg", "ag", "league"]].itertuples(index=False),
            strict=True,
        ):
            home, away, hg, ag, league = row
            for team in (home, away):
                if team not in ratings:
                    ratings[team] = _entry_rating(ratings, team_league, league, cfg)
                team_league[team] = league
            r_home, r_away = ratings[home], ratings[away]
            out_home[i], out_away[i] = r_home, r_away
            expected = 1.0 / (1.0 + 10.0 ** (-(r_home + cfg.home_advantage - r_away) / 400.0))
            actual = 1.0 if hg > ag else 0.5 if hg == ag else 0.0
            delta = cfg.k * _goal_multiplier(int(hg) - int(ag)) * (actual - expected)
            ratings[home] = r_home + delta
            ratings[away] = r_away - delta

    return pd.DataFrame(
        {"elo_home": out_home, "elo_away": out_away, "elo_diff": out_home - out_away},
        index=matches.index,
    )


def _league_mean(ratings: dict[str, float], team_league: dict[str, str], league: str) -> float:
    members = [ratings[t] for t, lg in team_league.items() if lg == league]
    return float(np.mean(members)) if members else math.nan


def _entry_rating(
    ratings: dict[str, float], team_league: dict[str, str], league: str, cfg: EloConfig
) -> float:
    """A team never seen before: start it at its league's current floor
    (the mean of the bottom quarter), or `cfg.initial` in a brand-new league."""
    members = sorted(ratings[t] for t, lg in team_league.items() if lg == league)
    if not members:
        return cfg.initial
    return float(np.mean(members[: max(1, len(members) // 4)]))


def _roll_season(
    ratings: dict[str, float],
    team_league: dict[str, str],
    next_season: pd.DataFrame,
    cfg: EloConfig,
) -> None:
    """Between seasons: teams changing division take the mean rating of the
    teams that went the other way, then every rating regresses toward its
    new league's mean."""
    next_league: dict[str, str] = {
        **dict(zip(next_season["home"], next_season["league"], strict=True)),
        **dict(zip(next_season["away"], next_season["league"], strict=True)),
    }
    movers_out: dict[str, list[float]] = defaultdict(list)
    for team, old in team_league.items():
        new = next_league.get(team)
        if new is not None and new != old:
            movers_out[old].append(ratings[team])
    for team, new in next_league.items():
        previous = team_league.get(team)
        if previous is not None and previous != new and movers_out.get(new):
            ratings[team] = float(np.mean(movers_out[new]))
    # Teams absent next season (relegated out of the dataset) keep their
    # rating in case they return, but stop counting toward any league's mean.
    team_league.clear()
    team_league.update({t: lg for t, lg in next_league.items() if t in ratings})
    for league in set(next_league.values()):
        mean = _league_mean(ratings, team_league, league)
        if math.isnan(mean):
            continue
        for team, lg in team_league.items():
            if lg == league:
                ratings[team] = ratings[team] + cfg.season_regression * (mean - ratings[team])


def elo_probabilities(
    matches: pd.DataFrame, elo: pd.DataFrame, seasons: Sequence[int] | None = None
) -> pd.DataFrame:
    """1X2 probabilities from `models.elo_baseline`, refit before each season
    on every earlier season (the first season is burn-in and gets NaN)."""
    out = pd.DataFrame(np.nan, index=matches.index, columns=["elo_H", "elo_D", "elo_A"])
    all_seasons = sorted(matches["season"].unique())
    for season in all_seasons[1:]:
        if seasons is not None and season not in seasons:
            continue
        history = (matches["season"] < season) & matches["result"].notna()
        observations = [
            (float(d), _SELECTION[r])
            for d, r in zip(
                elo.loc[history, "elo_diff"], matches.loc[history, "result"], strict=True
            )
        ]
        params = elo_baseline_model.fit(observations)
        target = matches["season"] == season
        probs = [params.predict(float(d)) for d in elo.loc[target, "elo_diff"]]
        out.loc[target, "elo_H"] = [p.home for p in probs]
        out.loc[target, "elo_D"] = [p.draw for p in probs]
        out.loc[target, "elo_A"] = [p.away for p in probs]
    return out


# --------------------------------------------------------------------------
# Dixon-Coles
# --------------------------------------------------------------------------


def outcome_probabilities(
    lam: np.ndarray, mu: np.ndarray, rho: float | np.ndarray, max_goals: int = 10
) -> np.ndarray:
    """Vectorized `models.scoreline_matrix.build` -> (P(H), P(D), P(A), P(over 2.5)).

    Same tau correction and the same renormalisation over the truncated
    grid; the unit tests pin it to `scoreline_matrix.build` cell for cell.
    """
    lam = np.asarray(lam, dtype=float)[:, None, None]
    mu = np.asarray(mu, dtype=float)[:, None, None]
    rho_arr = np.broadcast_to(np.asarray(rho, dtype=float), (lam.shape[0],))[:, None, None]
    goals = np.arange(max_goals + 1)
    x = goals[None, :, None]
    y = goals[None, None, :]
    grid = poisson.pmf(x, lam) * poisson.pmf(y, mu)
    tau = np.ones_like(grid)
    tau = np.where((x == 0) & (y == 0), 1.0 - lam * mu * rho_arr, tau)
    tau = np.where((x == 0) & (y == 1), 1.0 + lam * rho_arr, tau)
    tau = np.where((x == 1) & (y == 0), 1.0 + mu * rho_arr, tau)
    tau = np.where((x == 1) & (y == 1), 1.0 - rho_arr, tau)
    grid = np.maximum(grid * tau, 0.0)
    grid = grid / grid.sum(axis=(1, 2), keepdims=True)
    home = goals[:, None] > goals[None, :]
    draw = goals[:, None] == goals[None, :]
    over = (goals[:, None] + goals[None, :]) > 2
    p_home = (grid * home).sum(axis=(1, 2))
    p_draw = (grid * draw).sum(axis=(1, 2))
    p_away = (grid * (goals[:, None] < goals[None, :])).sum(axis=(1, 2))
    return np.column_stack([p_home, p_draw, p_away, (grid * over).sum(axis=(1, 2))])


def _team_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.TEAM, name)


def _week_start(ts: pd.Timestamp) -> pd.Timestamp:
    return (ts - pd.Timedelta(days=int(ts.weekday()))).normalize()


def dixon_coles_predictions(
    matches: pd.DataFrame,
    *,
    xi: float,
    window_days: int = 730,
    first_season: int | None = None,
) -> pd.DataFrame:
    """Weekly walk-forward Dixon-Coles probabilities for every match.

    For each country and each calendar week, fit once on that country's
    matches (both divisions) from the trailing `window_days` that kicked off
    before the week began, then price every match in the week.
    """
    columns = ["dc_lam", "dc_mu", "dc_H", "dc_D", "dc_A", "dc_over"]
    out = pd.DataFrame(np.nan, index=matches.index, columns=columns)
    country = matches["league"].str[0]
    week = matches["date"].map(_week_start)
    first = first_season if first_season is not None else int(matches["season"].min()) + 1

    team_ids = {t: _team_id(t) for t in pd.unique(matches[["home", "away"]].to_numpy().ravel())}
    league_matches = [
        LeagueMatch(
            fixture_id=derive_canonical_id(EntityType.FIXTURE, str(i)),
            home_team_id=team_ids[h],
            away_team_id=team_ids[a],
            home_goals=int(hg),
            away_goals=int(ag),
            kickoff_utc=datetime(d.year, d.month, d.day, 12, tzinfo=UTC),
        )
        for i, h, a, hg, ag, d in zip(
            matches.index,
            matches["home"],
            matches["away"],
            matches["hg"],
            matches["ag"],
            matches["date"],
            strict=True,
        )
    ]

    for c in sorted(country.unique()):
        in_country = np.flatnonzero((country == c).to_numpy())
        dates = matches["date"].to_numpy()[in_country]
        targets = in_country[matches["season"].to_numpy()[in_country] >= first]
        for wk in sorted(week.iloc[targets].unique()):
            wk_ts = pd.Timestamp(wk)
            train_mask = (dates < wk_ts.to_datetime64()) & (
                dates >= (wk_ts - pd.Timedelta(days=window_days)).to_datetime64()
            )
            train = [league_matches[j] for j in in_country[train_mask]]
            if len(train) < 200:
                continue
            reference = datetime(wk_ts.year, wk_ts.month, wk_ts.day, tzinfo=UTC)
            params = dixon_coles.fit(train, decay_reference=reference, xi=xi)
            rows = targets[(week.iloc[targets] == wk).to_numpy()]
            lam_mu = np.array(
                [
                    params.expected_goals(
                        league_matches[j].home_team_id, league_matches[j].away_team_id
                    )
                    for j in rows
                ]
            )
            probs = outcome_probabilities(lam_mu[:, 0], lam_mu[:, 1], params.rho)
            idx = matches.index[rows]
            out.loc[idx, "dc_lam"] = lam_mu[:, 0]
            out.loc[idx, "dc_mu"] = lam_mu[:, 1]
            out.loc[idx, ["dc_H", "dc_D", "dc_A", "dc_over"]] = probs
    return out


# --------------------------------------------------------------------------
# Rolling form
# --------------------------------------------------------------------------

_FORM_STATS = ("gf", "ga", "sf", "sa", "stf", "sta", "pts")


def compute_form(matches: pd.DataFrame, alpha: float = 0.15) -> pd.DataFrame:
    """Pre-match exponentially-weighted form for both sides of every match,
    plus days of rest since each side's previous league match."""
    state: dict[str, dict[str, float]] = {}
    last_played: dict[str, pd.Timestamp] = {}
    n = len(matches)
    cols = {f"{side}_{s}": np.full(n, np.nan) for side in ("h", "a") for s in _FORM_STATS}
    cols["h_rest"] = np.full(n, np.nan)
    cols["a_rest"] = np.full(n, np.nan)

    view = matches[["home", "away", "hg", "ag", "hs", "as_", "hst", "ast", "date"]]
    for pos, (home, away, hg, ag, hs, as_, hst, ast, date) in enumerate(
        view.itertuples(index=False)
    ):
        for side, team in (("h", home), ("a", away)):
            if team in state:
                for s in _FORM_STATS:
                    cols[f"{side}_{s}"][pos] = state[team].get(s, math.nan)
                cols[f"{side}_rest"][pos] = min((date - last_played[team]).days, 30)
        pts_home = 3.0 if hg > ag else 1.0 if hg == ag else 0.0
        pts_away = 3.0 if ag > hg else 1.0 if hg == ag else 0.0
        observed = {
            home: {
                "gf": hg,
                "ga": ag,
                "sf": hs,
                "sa": as_,
                "stf": hst,
                "sta": ast,
                "pts": pts_home,
            },
            away: {
                "gf": ag,
                "ga": hg,
                "sf": as_,
                "sa": hs,
                "stf": ast,
                "sta": hst,
                "pts": pts_away,
            },
        }
        for team, values in observed.items():
            current = state.setdefault(team, {})
            for s, v in values.items():
                v = float(v)
                if math.isnan(v):
                    continue
                current[s] = v if s not in current else (1 - alpha) * current[s] + alpha * v
            last_played[team] = date
    return pd.DataFrame(cols, index=matches.index)


def select_xi(
    matches: pd.DataFrame,
    candidates: Iterable[float],
    validation_seasons: Sequence[int],
) -> tuple[float, dict[float, float]]:
    """Choose the Dixon-Coles decay rate by mean log loss over top-flight
    matches in `validation_seasons` only."""
    mask = matches["season"].isin(validation_seasons) & (matches["tier"] == 1)
    actual = matches.loc[mask, "result"].map({"H": 0, "D": 1, "A": 2}).to_numpy()
    scores: dict[float, float] = {}
    for xi in candidates:
        preds = dixon_coles_predictions(
            matches.loc[matches["season"] <= max(validation_seasons)], xi=xi
        )
        probs = preds.loc[mask[mask].index, ["dc_H", "dc_D", "dc_A"]].to_numpy()
        ok = np.all(np.isfinite(probs), axis=1)
        scores[xi] = float(-np.mean(np.log(probs[ok, actual[ok]])))
    best = min(scores, key=lambda k: scores[k])
    return best, scores

"""Team news: the first signal in this project that beats Pinnacle's opening line.

The study found that between the pre-closing snapshot and kickoff, Pinnacle's
1X2 probabilities move ~2.5 percentage points on average, and that nothing in
results, shots or ratings data predicts that move. What moves a line is news.
This module adds the cheapest news there is: API-Football's per-fixture
injury and suspension lists.

Design:

- **Features**, per side: players listed as missing, as doubtful
  ("Questionable"), suspended, and *new* absences -- missing now but not listed
  for that team's previous fixture. New absences are the closest thing to
  fresh team news the free data offers, and they are the strongest feature.
- **Target**: not the match result but the *line move* -- the change in
  Pinnacle's log-odds (home and draw, relative to away) from opening to close.
  Results are mostly noise; the closing line is the market's own denoised
  verdict on the same news, so it is a far better training label for
  a few thousand matches.
- **Model**: ridge regression of the move on the features and the opening
  logits, fit only on earlier seasons. The prediction is the opening line
  shifted by the predicted move.

Free-plan limits (verified against the live API): seasons 2022-23 to 2024-25
only, 100 requests a day, 10 a minute, no batch fixture lookups. Injuries cost
one request per league-season, so the whole dataset is 30 requests. Each user
supplies their own key in `.env` (`SOCCER_QUANT_API_FOOTBALL_KEY`); the raw API
data is never committed.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd
from scipy.optimize import linear_sum_assignment

from soccer_quant.core.exceptions import DomainError
from soccer_quant.research import evaluation

BASE_URL = "https://v3.football.api-sports.io"
KEY_VARIABLE = "SOCCER_QUANT_API_FOOTBALL_KEY"
"""Read from the environment or `.env`; also a field on `config.Settings`."""

LEAGUE_IDS: dict[str, int] = {
    "E0": 39,
    "E1": 40,
    "SP1": 140,
    "SP2": 141,
    "D1": 78,
    "D2": 79,
    "I1": 135,
    "I2": 136,
    "F1": 61,
    "F2": 62,
}
FREE_PLAN_SEASONS: tuple[int, ...] = (2022, 2023, 2024)

MIN_RECORDS_PER_LEAGUE_SEASON = 500
"""A covered league-season has thousands of records; a few dozen means the
provider barely tracks that league, and its matches would wrongly look like
nobody was missing."""

SIDE_FEATURES: tuple[str, ...] = ("miss", "q", "susp", "new")
FEATURES: tuple[str, ...] = tuple(f"{side}_{f}" for side in ("h", "a") for f in SIDE_FEATURES)


class ApiFootballError(DomainError):
    """The API returned an error (bad key, plan limit, suspension). Fetching
    stops at the first one rather than spending more of the daily quota."""


@dataclass
class ApiFootballClient:
    """Cached, rate-limited API-Football client that never retries an error.

    Every response is written to `cache_dir`, keyed by endpoint and
    parameters, so a request is only ever paid for once.
    """

    key: str
    cache_dir: Path
    max_requests: int = 90
    min_interval: float = 7.0
    """Seconds between requests; the free plan allows 10 a minute."""
    http: httpx.Client | None = None
    spent: int = field(default=0, init=False)
    _last: float = field(default=0.0, init=False)

    def _path(self, endpoint: str, params: dict[str, Any]) -> Path:
        digest = hashlib.sha1((endpoint + json.dumps(params, sort_keys=True)).encode()).hexdigest()[
            :16
        ]
        return self.cache_dir / f"{endpoint.strip('/').replace('/', '_')}_{digest}.json"

    def get(self, endpoint: str, **params: Any) -> dict[str, Any]:
        path = self._path(endpoint, params)
        if path.exists():
            cached: dict[str, Any] = json.loads(path.read_text())
            return cached
        if self.spent >= self.max_requests:
            raise ApiFootballError(f"request budget of {self.max_requests} reached")
        wait = self.min_interval - (time.monotonic() - self._last)
        if self._last and wait > 0:
            time.sleep(wait)
        http = self.http or httpx.Client(timeout=60.0)
        try:
            response = http.get(
                f"{BASE_URL}{endpoint}", params=params, headers={"x-apisports-key": self.key}
            )
        finally:
            if self.http is None:
                http.close()
        self.spent += 1
        self._last = time.monotonic()
        data: dict[str, Any] = response.json()
        if data.get("errors"):
            raise ApiFootballError(f"{endpoint} {params}: {data['errors']}")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        return data


def fetch_injuries(
    client: ApiFootballClient,
    leagues: Iterable[str] = LEAGUE_IDS,
    seasons: Iterable[int] = FREE_PLAN_SEASONS,
) -> int:
    """Download (or read from cache) every league-season's injury list.
    Returns the number of records."""
    total = 0
    for season in seasons:
        for code in leagues:
            data = client.get("/injuries", league=LEAGUE_IDS[code], season=season)
            total += int(data.get("results", 0))
    return total


def load_injuries(cache_dir: Path) -> pd.DataFrame:
    """Every cached injury record as one row."""
    by_id = {v: k for k, v in LEAGUE_IDS.items()}
    rows = []
    for path in sorted(cache_dir.glob("injuries_*.json")):
        for record in json.loads(path.read_text()).get("response", []):
            league = by_id.get(record["league"]["id"])
            if league is None:
                continue
            rows.append(
                {
                    "league": league,
                    "season": record["league"]["season"],
                    "fixture_id": record["fixture"]["id"],
                    "timestamp": record["fixture"]["timestamp"],
                    "team": record["team"]["name"],
                    "player_id": record["player"]["id"],
                    "type": record["player"]["type"],
                    "reason": str(record["player"]["reason"] or ""),
                }
            )
    frame = pd.DataFrame(rows)
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["timestamp"], unit="s").dt.normalize()
    return frame


def _nearby(day: pd.Timestamp) -> tuple[pd.Timestamp, ...]:
    """football-data.co.uk dates are local; API-Football's are UTC."""
    return (day, day + pd.Timedelta(days=1), day - pd.Timedelta(days=1))


def map_team_names(injuries: pd.DataFrame, matches: pd.DataFrame) -> dict[tuple[str, str], str]:
    """API-Football team name -> football-data.co.uk team name, per league.

    Scores each candidate pair by how often both names play on the same days
    (the true pair co-occurs every matchday, wrong pairs only by chance), plus
    a small string-similarity tiebreak, then solves the one-to-one assignment.
    """
    mapping: dict[tuple[str, str], str] = {}
    for league in injuries["league"].unique():
        fd = matches[matches["league"] == league]
        af = injuries[injuries["league"] == league]
        if fd.empty or af.empty:
            continue
        playing: dict[pd.Timestamp, set[str]] = defaultdict(set)
        for day, home, away in zip(fd["date"], fd["home"], fd["away"], strict=True):
            for d in _nearby(pd.Timestamp(day)):
                playing[d] |= {home, away}
        counts: Counter[tuple[str, str]] = Counter()
        for day, team in af[["date", "team"]].drop_duplicates().itertuples(index=False):
            for candidate in playing.get(pd.Timestamp(day), ()):
                counts[(team, candidate)] += 1
        af_names = sorted(af["team"].unique())
        fd_names = sorted(set(fd["home"]) | set(fd["away"]))
        score = np.array(
            [
                [
                    counts[(a, f)]
                    + 5.0 * difflib.SequenceMatcher(None, a.lower(), f.lower()).ratio()
                    for f in fd_names
                ]
                for a in af_names
            ]
        )
        rows, cols = linear_sum_assignment(-score)
        for i, j in zip(rows, cols, strict=True):
            mapping[(str(league), af_names[i])] = fd_names[j]
    return mapping


def team_news_features(injuries: pd.DataFrame, matches: pd.DataFrame) -> pd.DataFrame:
    """Per match in `matches`: absences for each side (see module docstring).

    Matches with no record for a side get zeros -- API-Football lists every
    fixture a team has an absence for, so "no record" means "nobody missing".
    """
    out = pd.DataFrame(0.0, index=matches.index, columns=list(FEATURES))
    if injuries.empty:
        return out
    injuries = injuries.copy()
    mapping = map_team_names(injuries, matches)
    injuries["fd_team"] = [
        mapping.get((lg, t)) for lg, t in zip(injuries["league"], injuries["team"], strict=True)
    ]
    injuries = injuries.dropna(subset=["fd_team"]).sort_values("timestamp", kind="stable")

    per_fixture = (
        injuries.groupby(["league", "fd_team", "fixture_id", "timestamp", "date"], sort=False)
        .agg(
            players=("player_id", lambda s: frozenset(s)),
            miss=("type", lambda s: int((s == "Missing Fixture").sum())),
            q=("type", lambda s: int((s == "Questionable").sum())),
            susp=("reason", lambda s: int(s.str.contains("Card|Suspen", regex=True).sum())),
        )
        .reset_index()
        .sort_values("timestamp", kind="stable")
    )
    previous: dict[tuple[str, str], frozenset[int]] = {}
    new = []
    for league, team, players in zip(
        per_fixture["league"], per_fixture["fd_team"], per_fixture["players"], strict=True
    ):
        new.append(len(players - previous.get((league, team), frozenset())))
        previous[(league, team)] = players
    per_fixture["new"] = new
    lookup = {
        (lg, team, pd.Timestamp(day)): (m, q, s, n)
        for lg, team, day, m, q, s, n in per_fixture[
            ["league", "fd_team", "date", "miss", "q", "susp", "new"]
        ].itertuples(index=False)
    }
    for side, column in (("h", "home"), ("a", "away")):
        values = []
        for league, team, day in zip(
            matches["league"], matches[column], matches["date"], strict=True
        ):
            hit = next(
                (
                    lookup[k]
                    for d in _nearby(pd.Timestamp(day))
                    if (k := (league, team, d)) in lookup
                ),
                (0, 0, 0, 0),
            )
            values.append(hit)
        out[[f"{side}_{f}" for f in SIDE_FEATURES]] = np.array(values, dtype=float)
    return out


# --------------------------------------------------------------------------
# Line-move model
# --------------------------------------------------------------------------


def _logits(frame: pd.DataFrame, snapshot: str) -> np.ndarray:
    probs = np.clip(
        frame[[f"p_{snapshot}_H", f"p_{snapshot}_D", f"p_{snapshot}_A"]].to_numpy(float),
        1e-6,
        1.0,
    )
    logs = np.log(probs)
    return np.asarray(logs[:, :2] - logs[:, 2:3])


def _design(frame: pd.DataFrame) -> np.ndarray:
    x = frame[list(FEATURES)].to_numpy(float)
    return np.column_stack([x, np.minimum(x, 4.0), _logits(frame, "open"), np.ones(len(frame))])


@dataclass(frozen=True, slots=True)
class LineMoveModel:
    """Ridge regression of (closing - opening) log-odds on team news."""

    weights: np.ndarray

    def predicted_move(self, frame: pd.DataFrame) -> np.ndarray:
        return np.asarray(_design(frame) @ self.weights)

    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        """Opening line shifted by the predicted move, as (H, D, A)."""
        z = _logits(frame, "open") + self.predicted_move(frame)
        z = np.column_stack([z, np.zeros(len(frame))])
        z = z - z.max(axis=1, keepdims=True)
        p = np.exp(z)
        return np.asarray(p / p.sum(axis=1, keepdims=True))


def fit_line_move(frame: pd.DataFrame, *, ridge: float = 5.0) -> LineMoveModel:
    if frame.empty:
        raise DomainError("cannot fit a line-move model with no matches")
    design = _design(frame)
    target = _logits(frame, "close") - _logits(frame, "open")
    weights = np.linalg.solve(
        design.T @ design + ridge * np.eye(design.shape[1]), design.T @ target
    )
    return LineMoveModel(weights=weights)


def walk_forward(frame: pd.DataFrame, test_seasons: Sequence[int]) -> pd.DataFrame:
    """For each test season, fit on every earlier season in `frame` and score.

    `frame` needs `FEATURES`, Pinnacle opening/closing probabilities, `result`
    and `season`. Returns one row per test season plus a pooled row.
    """
    rows = []
    pooled: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, pd.DataFrame]] = []
    for season in test_seasons:
        train = frame[frame["season"] < season]
        test = frame[frame["season"] == season]
        if train.empty or test.empty:
            continue
        model = fit_line_move(train)
        actual = evaluation.outcome_indices(test["result"])
        ll_model = evaluation.log_loss(model.predict(test), actual)
        ll_open = evaluation.log_loss(test[["p_open_H", "p_open_D", "p_open_A"]].to_numpy(), actual)
        ll_close = evaluation.log_loss(
            test[["p_close_H", "p_close_D", "p_close_A"]].to_numpy(), actual
        )
        move = (_logits(test, "close") - _logits(test, "open"))[:, 0]
        rows.append(_score_row(str(season), test, ll_model, ll_open, ll_close, move, model))
        pooled.append((ll_model, ll_open, ll_close, model.predicted_move(test)[:, 0], test))
    if len(pooled) > 1:
        ll_model = np.concatenate([p[0] for p in pooled])
        ll_open = np.concatenate([p[1] for p in pooled])
        ll_close = np.concatenate([p[2] for p in pooled])
        tests = pd.concat([p[4] for p in pooled])
        predicted = np.concatenate([p[3] for p in pooled])
        actual_move = (_logits(tests, "close") - _logits(tests, "open"))[:, 0]
        rows.append(
            _score_row("Pooled", tests, ll_model, ll_open, ll_close, actual_move, None, predicted)
        )
    return pd.DataFrame(rows)


def _score_row(
    label: str,
    test: pd.DataFrame,
    ll_model: np.ndarray,
    ll_open: np.ndarray,
    ll_close: np.ndarray,
    actual_move: np.ndarray,
    model: LineMoveModel | None,
    predicted_move: np.ndarray | None = None,
) -> dict[str, Any]:
    dates = pd.to_datetime(test["date"])
    groups = (dates - pd.to_timedelta(dates.dt.weekday, unit="D")).dt.strftime("%Y-%m-%d")
    vs_open = evaluation.paired_bootstrap(ll_model, ll_open, groups.to_numpy())
    vs_close = evaluation.paired_bootstrap(ll_model, ll_close, groups.to_numpy())
    if predicted_move is None and model is not None:
        predicted_move = model.predicted_move(test)[:, 0]
    assert predicted_move is not None
    gap = float(ll_open.mean() - ll_close.mean())
    return {
        "season": label,
        "n": len(test),
        "d_open": vs_open[0],
        "d_open_low": vs_open[1],
        "d_open_high": vs_open[2],
        "d_close": vs_close[0],
        "d_close_low": vs_close[1],
        "d_close_high": vs_close[2],
        "gap_closed": float((ll_open.mean() - ll_model.mean()) / gap) if gap > 0 else np.nan,
        "move_corr": float(np.corrcoef(actual_move, predicted_move)[0, 1]),
    }


def evaluate(cache_dir: Path, table: pd.DataFrame) -> pd.DataFrame:
    """Attach team news to the study's match table and run the walk-forward
    test on every season after the first one with data. Empty if no cache."""
    injuries = load_injuries(cache_dir)
    if injuries.empty:
        return pd.DataFrame()
    # Only league-seasons API-Football actually covers (it lists a handful of
    # records for some second divisions, which would read as "nobody missing").
    counts = injuries.groupby(["league", "season"]).size()
    covered_keys = {key for key, n in counts.items() if n >= MIN_RECORDS_PER_LEAGUE_SEASON}
    in_coverage = [
        (lg, int(s)) in covered_keys for lg, s in zip(table["league"], table["season"], strict=True)
    ]
    covered = table[in_coverage].dropna(subset=["p_open_H", "p_close_H"])
    frame = pd.concat([covered, team_news_features(injuries, covered)], axis=1)
    seasons = sorted(int(s) for s in frame["season"].unique())
    return walk_forward(frame, seasons[1:])


def main(argv: list[str] | None = None) -> int:
    """`python -m soccer_quant.research.team_news` -- download the injury lists
    with your own key (`API_FOOTBALL_KEY` in the environment or `.env`)."""
    parser = argparse.ArgumentParser(prog="python -m soccer_quant.research.team_news")
    parser.add_argument("--cache", type=Path, default=Path("data/api_football"))
    parser.add_argument("--max-requests", type=int, default=40)
    args = parser.parse_args(argv)
    key = os.environ.get(KEY_VARIABLE)
    env = Path(".env")
    if not key and env.exists():
        for line in env.read_text().splitlines():
            if line.startswith(f"{KEY_VARIABLE}="):
                key = line.split("=", 1)[1].strip()
    if not key:
        print(f"Set {KEY_VARIABLE} in .env (free key from dashboard.api-football.com).")
        return 1
    client = ApiFootballClient(key=key, cache_dir=args.cache, max_requests=args.max_requests)
    try:
        records = fetch_injuries(client)
    except ApiFootballError as error:
        print(f"Stopped after {client.spent} new requests: {error}")
        return 1
    print(f"{records:,} injury records cached in {args.cache} ({client.spent} new requests)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

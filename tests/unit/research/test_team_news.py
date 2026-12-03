"""Tests for soccer_quant.research.team_news (no network: mocked HTTP and a
synthetic cache)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
import pytest

from soccer_quant.research import team_news as tn


def _client(tmp_path: Path, handler: object, **kwargs: object) -> tn.ApiFootballClient:
    http = httpx.Client(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]
    return tn.ApiFootballClient(
        key="k", cache_dir=tmp_path, http=http, min_interval=0.0, **kwargs  # type: ignore[arg-type]
    )


class TestClient:
    def test_caches_and_never_pays_twice(self, tmp_path: Path) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            assert request.headers["x-apisports-key"] == "k"
            return httpx.Response(200, json={"errors": [], "results": 1, "response": [1]})

        client = _client(tmp_path, handler)
        assert client.get("/injuries", league=39, season=2024)["results"] == 1
        assert client.get("/injuries", league=39, season=2024)["results"] == 1
        assert len(calls) == 1
        assert client.spent == 1

    def test_stops_at_the_first_error_and_caches_nothing(self, tmp_path: Path) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"errors": {"access": "suspended"}, "results": 0})

        client = _client(tmp_path, handler)
        with pytest.raises(tn.ApiFootballError, match="suspended"):
            tn.fetch_injuries(client, ["E0", "D1"], [2024])
        assert client.spent == 1
        assert not list(tmp_path.glob("*.json"))

    def test_respects_the_request_budget(self, tmp_path: Path) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"errors": [], "results": 0, "response": []})

        client = _client(tmp_path, handler, max_requests=2)
        with pytest.raises(tn.ApiFootballError, match="budget"):
            tn.fetch_injuries(client, ["E0", "D1", "I1"], [2024])
        assert client.spent == 2


# ---------------------------------------------------------------------------
# Synthetic league: two API names that differ from football-data's.
# ---------------------------------------------------------------------------

AF_TO_FD = {
    "Manchester United": "Man United",
    "Wolverhampton Wanderers": "Wolves",
    "Arsenal": "Arsenal",
    "Chelsea": "Chelsea",
}


def _matches() -> pd.DataFrame:
    rows = []
    teams = list(AF_TO_FD.values())
    day = pd.Timestamp("2023-08-12")
    for week in range(12):
        pairs = (
            [(teams[0], teams[1]), (teams[2], teams[3])]
            if week % 2
            else [(teams[0], teams[2]), (teams[1], teams[3])]
        )
        for home, away in pairs:
            rows.append({"league": "E0", "season": 2023, "date": day, "home": home, "away": away})
        day += pd.Timedelta(days=7)
    return pd.DataFrame(rows)


def _injury_cache(tmp_path: Path, matches: pd.DataFrame) -> None:
    fd_to_af = {v: k for k, v in AF_TO_FD.items()}
    records = []
    for fixture_id, (day, home, away) in enumerate(
        zip(matches["date"], matches["home"], matches["away"], strict=True), start=1
    ):
        ts = int(pd.Timestamp(str(day)).tz_localize("UTC").timestamp()) + 15 * 3600
        # Man United lose a different player every match: always "new" absences.
        for team in (str(home), str(away)):
            players = [fixture_id * 10] if team == "Man United" else [7]
            for pid in players:
                records.append(
                    {
                        "player": {"id": pid, "type": "Missing Fixture", "reason": "Knee Injury"},
                        "team": {"name": fd_to_af[team]},
                        "fixture": {"id": fixture_id, "timestamp": ts},
                        "league": {"id": 39, "season": 2023},
                    }
                )
    (tmp_path / "injuries_abc.json").write_text(json.dumps({"response": records}))


class TestFeatures:
    def test_names_are_mapped_and_new_absences_counted(self, tmp_path: Path) -> None:
        matches = _matches()
        _injury_cache(tmp_path, matches)
        injuries = tn.load_injuries(tmp_path)
        mapping = tn.map_team_names(injuries, matches)
        assert {af: mapping[("E0", af)] for af in AF_TO_FD} == AF_TO_FD

        features = tn.team_news_features(injuries, matches)
        united_home = matches["home"] == "Man United"
        assert (features.loc[united_home, "h_new"] == 1).all()
        assert (features.loc[united_home, "h_miss"] == 1).all()
        # Everyone else loses the same player 7 every week: new only on first sighting.
        arsenal_home = matches.index[matches["home"] == "Arsenal"]
        assert features.loc[arsenal_home[1:], "h_new"].eq(0).all()

    def test_empty_cache_gives_no_evaluation(self, tmp_path: Path) -> None:
        assert tn.evaluate(tmp_path, _matches()).empty


class TestLineMoveModel:
    def test_recovers_a_planted_news_effect_walk_forward(self) -> None:
        rng = np.random.default_rng(0)
        n = 6000
        frame = pd.DataFrame({f: rng.poisson(1.0, n).astype(float) for f in tn.FEATURES})
        open_p = rng.dirichlet([5, 3, 3], n)
        logit = np.log(open_p[:, :2] / open_p[:, 2:3])
        news = 0.15 * (frame["a_new"] - frame["h_new"]).to_numpy()
        close_logit = logit + np.column_stack([news, np.zeros(n)])
        close = np.exp(np.column_stack([close_logit, np.zeros(n)]))
        close /= close.sum(axis=1, keepdims=True)
        for i, o in enumerate("HDA"):
            frame[f"p_open_{o}"] = open_p[:, i]
            frame[f"p_close_{o}"] = close[:, i]
        frame["result"] = ["HDA"[rng.choice(3, p=p)] for p in close]
        frame["season"] = np.repeat([2022, 2023, 2024], n // 3)
        frame["date"] = pd.Timestamp("2023-01-02") + pd.to_timedelta(np.arange(n) // 10, unit="D")

        table = tn.walk_forward(frame, [2023, 2024])
        assert list(table["season"]) == ["2023", "2024", "Pooled"]
        pooled = table.iloc[-1]
        assert pooled["move_corr"] > 0.9
        assert pooled["d_open"] < 0
        assert pooled["gap_closed"] > 0.5


def test_main_without_a_key_explains_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(tn.KEY_VARIABLE, raising=False)
    monkeypatch.chdir(tmp_path)
    assert tn.main(["--cache", str(tmp_path / "c")]) == 1
    assert tn.KEY_VARIABLE in capsys.readouterr().out

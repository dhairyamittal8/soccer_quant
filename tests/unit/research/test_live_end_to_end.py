"""`research.live.build` end to end on synthetic season files in
football-data.co.uk's format (Pinnacle columns before 2025-26, Betfair
Exchange from 2024-25), plus an upcoming-fixtures file -- no network."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from soccer_quant.research import football_data, live

TEAMS = {
    "E0": ("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot"),
    "E1": ("Golf", "Hotel", "India", "Juliet", "Kilo", "Lima"),
}
STRENGTH = dict(zip(TEAMS["E0"] + TEAMS["E1"], np.linspace(0.6, -0.6, 12), strict=True))
TODAY = date(2026, 10, 15)


def _prices(home: str, away: str, margin: float) -> list[str]:
    p_home = 1 / (1 + np.exp(-(STRENGTH[home] - STRENGTH[away] + 0.25) * 2))
    p = np.array([p_home * 0.74, 0.26, (1 - p_home) * 0.74])
    p = p / p.sum()
    return [f"{1 / (v * margin):.2f}" for v in p]


def _row(
    code: str,
    day: pd.Timestamp,
    home: str,
    away: str,
    season: int,
    goals: tuple[int, int] | None,
    rng: np.random.Generator,
) -> str:
    soft = _prices(home, away, 1.05 - rng.choice([0.0, 0.1]))
    sharp = _prices(home, away, 1.02)
    pinnacle = sharp if season < 2025 else ["", "", ""]
    exchange = sharp if season >= 2024 else ["", "", ""]
    hg, ag = goals if goals else ("", "")
    return ",".join(
        [
            code,
            day.strftime("%d/%m/%Y"),
            home,
            away,
            str(hg),
            str(ag),
            "12",
            "9",
            "5",
            "3",
            *soft,
            *soft,
            *pinnacle,
            *pinnacle,
            *exchange,
            *exchange,
        ]
    )


HEADER = (
    "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,HS,AS,HST,AST,"
    "B365H,B365D,B365A,WHH,WHD,WHA,PSH,PSD,PSA,PSCH,PSCD,PSCA,"
    "BFEH,BFED,BFEA,BFECH,BFECD,BFECA"
)


@pytest.fixture(scope="module")
def data_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("live")
    rng = np.random.default_rng(5)
    for season in range(live.FIRST_HISTORY_SEASON, 2027):
        rounds = 2 if season == 2026 else 4
        for code, teams in TEAMS.items():
            lines = [HEADER]
            day = pd.Timestamp(f"{season}-08-01")
            for _ in range(rounds):
                for home in teams:
                    for away in teams:
                        if home == away:
                            continue
                        lam = float(np.exp(0.2 + STRENGTH[home] - STRENGTH[away]))
                        mu = float(np.exp(STRENGTH[away] - STRENGTH[home]))
                        goals = (int(rng.poisson(lam)), int(rng.poisson(mu)))
                        lines.append(_row(code, day, home, away, season, goals, rng))
                        day += pd.Timedelta(days=2)
            (directory / f"{code}_{football_data.season_code(season)}.csv").write_text(
                "\n".join(lines) + "\n"
            )
    fixtures = [HEADER]
    for home, away in (("Alpha", "Foxtrot"), ("Echo", "Bravo")):
        fixtures.append(_row("E0", pd.Timestamp("2026-10-17"), home, away, 2026, None, rng))
    (directory / "fixtures.csv").write_text("\n".join(fixtures) + "\n")
    return directory


def test_build_prices_upcoming_fixtures_and_runs_the_forward_test(
    data_dir: Path, tmp_path: Path
) -> None:
    result = live.build(data_dir, TODAY)

    board = result.board
    assert sorted(board["home"]) == ["Alpha", "Echo"]
    fair = board[list(live.FAIR_COLS)].to_numpy(dtype=float)
    np.testing.assert_allclose(fair.sum(axis=1), 1.0, atol=1e-6)
    model = board[list(live.PROB_COLS)].to_numpy(dtype=float)
    assert np.isfinite(model).all()
    alpha = board[board["home"] == "Alpha"].iloc[0]
    assert alpha["fair_H"] > 0.5  # strongest side at home to the weakest
    assert alpha["dc_H"] > alpha["dc_A"]

    assert set(result.forward["model"]) >= {"Log-pool ensemble", "Betfair Exchange closing"}
    assert set(result.weights["source"]) == set(live.LIVE_SOURCES)
    assert result.news_source == "none"

    live.write(result, tmp_path)
    text = (tmp_path / "board.md").read_text()
    assert "Alpha v Foxtrot" in text
    assert "## Forward test" in text
    assert (tmp_path / "board.csv").exists()

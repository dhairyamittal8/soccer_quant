"""The whole study, end to end, on synthetic season CSVs written to disk in
football-data.co.uk's own format -- exercising download (mocked HTTP),
loading, every walk-forward stage, both combiners, strategy selection and
the report, with no network access."""

from __future__ import annotations

from pathlib import Path

import httpx
import numpy as np
import pandas as pd
import pytest

from soccer_quant.research import football_data, report, stacking, study

TEAMS = {
    "E0": ("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot"),
    "E1": ("Golf", "Hotel", "India", "Juliet", "Kilo", "Lima"),
}
STRENGTH = dict(
    zip(
        TEAMS["E0"] + TEAMS["E1"],
        np.linspace(0.6, -0.6, 12),
        strict=True,
    )
)


def _price(p: float, margin: float) -> str:
    return f"{1 / (p * margin):.2f}"


def _season_csv(code: str, start_year: int, rng: np.random.Generator) -> str:
    header = (
        "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,HS,AS,HST,AST,"
        "B365H,B365D,B365A,WHH,WHD,WHA,PSH,PSD,PSA,PSCH,PSCD,PSCA,"
        "P>2.5,P<2.5,PC>2.5,PC<2.5"
    )
    lines = [header]
    day = pd.Timestamp(f"{start_year}-08-01")
    for _ in range(4):
        for home in TEAMS[code]:
            for away in TEAMS[code]:
                if home == away:
                    continue
                lam = float(np.exp(0.2 + STRENGTH[home] - STRENGTH[away]))
                mu = float(np.exp(STRENGTH[away] - STRENGTH[home]))
                hg, ag = int(rng.poisson(lam)), int(rng.poisson(mu))
                p_home = 1 / (1 + np.exp(-(STRENGTH[home] - STRENGTH[away] + 0.25) * 2))
                p = np.array([p_home * 0.75, 0.25, (1 - p_home) * 0.75])
                p = p / p.sum()
                soft = [_price(v, 1.06 - rng.choice([0.0, 0.09])) for v in p]
                sharp = [_price(v, 1.025) for v in p]
                lines.append(
                    ",".join(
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
                            *sharp,
                            *sharp,
                            "1.95",
                            "1.95",
                            "1.95",
                            "1.95",
                        ]
                    )
                )
                day += pd.Timedelta(days=2)
    return "\n".join(lines) + "\n"


@pytest.fixture(scope="module")
def data_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("football_data")
    rng = np.random.default_rng(11)
    for start_year in range(study.FIRST_SEASON, max(study.TEST_SEASONS) + 1):
        # Relegate/promote one team per season so cross-division Elo hand-off runs.
        if start_year % 2:
            TEAMS["E0"], TEAMS["E1"] = (
                (*TEAMS["E0"][:-1], TEAMS["E1"][0]),
                (TEAMS["E0"][-1], *TEAMS["E1"][1:]),
            )
        for code in TEAMS:
            path = directory / f"{code}_{football_data.season_code(start_year)}.csv"
            path.write_text(_season_csv(code, start_year, rng))
    return directory


def test_download_uses_the_cache_and_fetches_missing_files(tmp_path: Path) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, content=b"Div,Date\n")

    (tmp_path / "E0_1920.csv").write_text("cached")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    paths = football_data.download(tmp_path, ["E0", "D1"], [2019], client=client)
    assert [p.name for p in paths] == ["E0_1920.csv", "D1_1920.csv"]
    assert requested == [f"{football_data.BASE_URL}/1920/D1.csv"]
    assert (tmp_path / "E0_1920.csv").read_text() == "cached"


def test_load_matches_rejects_an_empty_directory(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="no season files"):
        football_data.load_matches(tmp_path, ["E0"], [2019])


def test_full_study_and_report(data_dir: Path, tmp_path: Path) -> None:
    result = study.run(data_dir, download=False, log=lambda _: None)

    test = study.evaluable(result.table, study.TEST_SEASONS)
    assert len(test) > 1000
    assert result.xi in study.XI_CANDIDATES
    assert set(result.ensemble_weights["source"]) == set(stacking.BASE_SOURCES)
    assert "closing_line" in set(result.closing_challenge_weights["source"])
    # Every prediction column is a probability distribution where present.
    for cols in study.MODEL_COLUMNS.values():
        probs = test[list(cols)].to_numpy(dtype=float)
        np.testing.assert_allclose(probs.sum(axis=1), 1.0, atol=1e-6)

    # No model ever predicts the burn-in season.
    burn_in = result.table["season"] == study.FIRST_SEASON
    assert result.table.loc[burn_in, ["dc_H", "elo_H", "lp_H"]].isna().all().all()

    summary = report.write(result, tmp_path)
    assert summary["n_test_matches"] == len(test)
    assert (tmp_path / "RESULTS.md").read_text().startswith("# Results")

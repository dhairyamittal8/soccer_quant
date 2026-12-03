"""End-to-end check of the report layer on a synthetic `StudyResult`: every
figure and table renders, and the CLI round-trips through its cache."""

from __future__ import annotations

import json
import pickle
from pathlib import Path

import numpy as np
import pandas as pd

from soccer_quant.research import __main__ as cli
from soccer_quant.research import betting, report, study


def _synthetic_result(seed: int = 0) -> study.StudyResult:
    rng = np.random.default_rng(seed)
    rows = []
    leagues = ("E0", "E1")
    for season in (*study.VALIDATION_SEASONS, *study.TEST_SEASONS):
        for i in range(120):
            fair = rng.dirichlet([4.0, 2.6, 3.0])
            result = "HDA"[int(rng.choice(3, p=fair))]
            row: dict[str, object] = {
                "league": leagues[i % 2],
                "tier": 1 + i % 2,
                "season": season,
                "date": pd.Timestamp(f"{season}-09-01") + pd.Timedelta(days=i),
                "result": result,
                "over": int(rng.random() < 0.5),
            }
            for snapshot in ("open", "close"):
                noise = rng.normal(0, 0.01, 3)
                p = np.clip(fair + noise, 0.02, None)
                p = p / p.sum()
                for o, v in zip("HDA", p, strict=True):
                    row[f"p_{snapshot}_{o}"] = v
                row[f"p_{snapshot}_over"] = 0.5
            for o, v in zip("HDA", fair, strict=True):
                row[f"ps_open_{o}"] = 1 / (v * 1.04)
                row[f"best_open_{o}"] = 1 / (v * 1.04) * rng.choice([1.0, 1.1])
                row[f"best_open_book_{o}"] = "WH"
            for prefix in ("elo", "dc", "gbm", "ens", "lp", "cx"):
                p = np.clip(fair + rng.normal(0, 0.03, 3), 0.02, None)
                p = p / p.sum()
                for o, v in zip("HDA", p, strict=True):
                    row[f"{prefix}_{o}"] = v
            row["dc_over"] = 0.5
            rows.append(row)
    table = pd.DataFrame(rows)
    weights = pd.DataFrame(
        [
            {"season": s, "source": src, "weight": w}
            for s in study.TEST_SEASONS
            for src, w in (("market", 1.1), ("elo", -0.1))
        ]
    )
    strategy = betting.Strategy(0.02, 10.0)
    return study.StudyResult(
        table=table,
        xi=0.003,
        xi_scores={0.0018: 0.97, 0.003: 0.96},
        ensemble_weights=weights,
        strategy=strategy,
        strategy_grid=pd.DataFrame(),
        market_strategy=strategy,
        market_strategy_grid=pd.DataFrame(),
        timings={"load": 1.0},
        closing_challenge_weights=weights,
    )


def test_report_writes_every_artifact(tmp_path: Path) -> None:
    summary = report.write(_synthetic_result(), tmp_path)
    for name in ("model_skill", "calibration", "equity_curve", "clv_distribution"):
        assert (tmp_path / "figures" / f"{name}.png").stat().st_size > 10_000
    markdown = (tmp_path / "RESULTS.md").read_text()
    assert "## Headline findings" in markdown
    assert "Log-pool ensemble" in markdown
    on_disk = json.loads((tmp_path / "summary.json").read_text())
    assert on_disk["n_test_matches"] == summary["n_test_matches"] == 720
    assert {r["model"] for r in on_disk["scores_all"]} == set(study.MODEL_COLUMNS)


def test_evaluable_requires_every_model_column() -> None:
    result = _synthetic_result()
    table = result.table.copy()
    table.loc[0, "lp_H"] = np.nan
    assert len(study.evaluable(table, study.VALIDATION_SEASONS)) == 359


def test_cli_reuses_a_cached_study(tmp_path: Path) -> None:
    cache = tmp_path / "study.pkl"
    cache.write_bytes(pickle.dumps(_synthetic_result()))
    out = tmp_path / "reports"
    no_news = str(tmp_path / "no_team_news")
    assert cli.main(["--cache", str(cache), "--out", str(out), "--team-news-dir", no_news]) == 0
    assert (out / "RESULTS.md").exists()

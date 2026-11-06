"""integrations/sportsbet: optional extra, offline only (synthetic and
sports-betting's own bundled sample data; no network)."""

from __future__ import annotations

import dataclasses
import math
from pathlib import Path

import pytest

pytest.importorskip("sportsbet")

from soccer_quant import integrations
from soccer_quant.arbforge.backtest import run_backtest
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.models import (
    HistoricalMatch,
    default_predictors,
    load_csvs,
    pre_match_features,
    run_walk_forward,
)
from soccer_quant.arbforge.models.history import SOFT_BOOKS
from soccer_quant.arbforge.models.synthetic import write_league
from soccer_quant.integrations import sportsbet
from soccer_quant.integrations.sportsbet.bettors import (
    FACTORIES,
    SportsbetPredictor,
    odds_comparison_bettor,
)
from soccer_quant.integrations.sportsbet.data import MARKETS_1X2, to_frames

NAMES = sorted(FACTORIES)


@pytest.fixture(scope="module")
def matches(tmp_path_factory: pytest.TempPathFactory) -> list[HistoricalMatch]:
    d = tmp_path_factory.mktemp("sb")
    return load_csvs([write_league(d / "E0.csv", seasons=4, teams=12, seed=9)]).matches


class TestFrames:
    def test_shapes_and_conventions(self, matches: list[HistoricalMatch]) -> None:
        ms = matches[:20]
        x, y, o = to_frames(ms, pre_match_features(ms))
        assert len(x) == len(y) == len(o) == 20
        assert x.index.name == "date"
        assert str(x.index.tz) == "UTC"
        assert {"league", "division", "year", "home_team", "away_team", "elo_diff"} <= set(
            x.columns
        )
        assert list(y.columns) == [f"{m}__postplay__0min" for m in MARKETS_1X2]
        assert list(o.columns) == [f"market_average__{m}__preplay__0min" for m in MARKETS_1X2]
        assert (y.sum(axis=1) == 1).all()

    def test_odds_types_use_soft_books_only(self, matches: list[HistoricalMatch]) -> None:
        m = matches[0]
        soft = [t for b, t in m.pre_1x2.items() if b in SOFT_BOOKS]
        feats = pre_match_features([m])
        _, _, avg = to_frames([m], feats)
        _, _, mx = to_frames([m], feats, odds_type="market_maximum")
        assert avg.iloc[0, 0] == pytest.approx(sum(float(t[0]) for t in soft) / len(soft))
        assert mx.iloc[0, 0] == pytest.approx(max(float(t[0]) for t in soft))
        with pytest.raises(ValueError, match="odds_type"):
            to_frames([m], feats, odds_type="pinnacle")

    def test_missing_soft_odds_are_nan(self, matches: list[HistoricalMatch]) -> None:
        m = dataclasses.replace(matches[0], pre_1x2={})
        _, _, o = to_frames([m], pre_match_features([m]))
        assert math.isnan(o.iloc[0, 0])

    def test_same_conventions_as_sportsbet_dataloader(self) -> None:
        """sports-betting's own (offline) sample loader produces the same
        column conventions our converter emits."""
        from sportsbet.dataloaders import DataLoader
        from sportsbet.sources import SampleSoccerOdds, SampleSoccerStats

        dl = DataLoader(
            param_grid={"league": ["England"]}, stats=SampleSoccerStats(), odds=SampleSoccerOdds()
        )
        x, y, o = dl.extract_train_data(odds_type="market_average")
        assert y is not None
        assert o is not None
        assert x.index.name == "date"
        for m in MARKETS_1X2:
            assert f"{m}__postplay__0min" in y.columns
            assert f"market_average__{m}__preplay__0min" in o.columns


class TestPredictors:
    @pytest.mark.parametrize("name", NAMES)
    def test_probabilities_are_valid(self, matches: list[HistoricalMatch], name: str) -> None:
        result = run_walk_forward(
            matches, default_predictors(matches, [name], sportsbet.predictor_factories(matches))
        )
        assert result.rows
        for row in result.rows:
            p = row.probs[name]
            assert sum(p) == pytest.approx(1.0)
            assert all(0.0 <= v <= 1.0 for v in p)

    @pytest.mark.parametrize("name", NAMES)
    def test_no_leakage_from_future_results(
        self, matches: list[HistoricalMatch], name: str
    ) -> None:
        test_2022 = [m for m in matches if m.season == 2022]
        cutoff = test_2022[len(test_2022) // 2].kickoff
        tampered = [
            (
                m
                if m.kickoff < cutoff
                else dataclasses.replace(m, home_goals=m.away_goals + 2, away_goals=0)
            )
            for m in matches
        ]

        def run(ms: list[HistoricalMatch]) -> dict[str, tuple[float, float, float]]:
            res = run_walk_forward(
                ms, default_predictors(ms, [name], sportsbet.predictor_factories(ms))
            )
            return {r.match.match_id: r.probs[name] for r in res.rows if r.match.kickoff < cutoff}

        a, b = run(matches), run(tampered)
        assert a
        assert a.keys() == b.keys()
        for key, probs in a.items():
            assert probs == pytest.approx(b[key])

    def test_odds_comparison_equals_normalized_average_implied(
        self, matches: list[HistoricalMatch]
    ) -> None:
        """Independent cross-check: with alpha=0, sports-betting's consensus
        is the normalized 1/average-soft-price."""
        history = [m for m in matches if m.season < 2021]
        targets = [m for m in matches if m.season == 2021][:10]
        pred = SportsbetPredictor("x", odds_comparison_bettor, matches)
        for m, probs in zip(targets, pred.predict(history, targets), strict=True):
            assert probs is not None
            soft = [t for b, t in m.pre_1x2.items() if b in SOFT_BOOKS]
            inv = [1 / (sum(float(t[i]) for t in soft) / len(soft)) for i in range(3)]
            assert probs == pytest.approx(tuple(v / sum(inv) for v in inv))

    def test_too_little_history_returns_none(self, matches: list[HistoricalMatch]) -> None:
        pred = SportsbetPredictor("x", odds_comparison_bettor, matches)
        assert pred.predict(matches[:10], matches[10:12]) == [None, None]
        assert pred.predict(matches[:10], []) == []


def test_backtest_gates_sportsbet_models(matches: list[HistoricalMatch]) -> None:
    report = run_backtest(
        matches,
        ArbForgeSettings(),
        models=["sportsbet_odds_comparison"],
        min_bets=5,
        synthetic=True,
    )
    assert "sportsbet_odds_comparison" in report.gates
    assert not report.gates["sportsbet_odds_comparison"].passed  # synthetic: never trusted


def test_clear_error_when_extra_missing(
    monkeypatch: pytest.MonkeyPatch, matches: list[HistoricalMatch]
) -> None:
    monkeypatch.setattr(integrations.sportsbet, "available", lambda: False)
    with pytest.raises(ModuleNotFoundError, match="--extra sportsbet"):
        sportsbet.predictor_factories(matches)


def test_execution_module_never_loaded() -> None:
    import sys

    assert not [m for m in sys.modules if m.startswith(("sportsbet.execution", "playwright"))]
    assert Path(sportsbet.__file__).parent.name == "sportsbet"

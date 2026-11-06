from __future__ import annotations

import dataclasses
import random
from pathlib import Path

import pytest

from soccer_quant.arbforge.models import (
    HistoricalMatch,
    default_predictors,
    load_csvs,
    run_walk_forward,
)
from soccer_quant.arbforge.models.blend import (
    BlendModel,
    CalibratedModel,
    calibrate,
    fit_calibration,
    fit_weights,
    pool,
)
from soccer_quant.arbforge.models.synthetic import write_league
from soccer_quant.arbforge.models.walkforward import ConstantBaseline, market_probs


@pytest.fixture(scope="module")
def matches(tmp_path_factory: pytest.TempPathFactory) -> list[HistoricalMatch]:
    d: Path = tmp_path_factory.mktemp("blend")
    return load_csvs([write_league(d / "E0.csv", seasons=4, teams=12, seed=21)]).matches


class TestPool:
    def test_limits(self) -> None:
        model, market = (0.6, 0.25, 0.15), (0.45, 0.30, 0.25)
        assert pool(model, market, 0.0, 1.0) == pytest.approx(market)
        assert pool(model, market, 1.0, 0.0) == pytest.approx(model)
        assert sum(pool(model, market, 0.4, 0.8)) == pytest.approx(1.0)

    def test_zero_probabilities_are_safe(self) -> None:
        p = pool((1.0, 0.0, 0.0), (0.5, 0.3, 0.2), 1.0, 1.0)
        assert sum(p) == pytest.approx(1.0)
        assert p[0] > 0.99


def test_fit_weights_recovers_generating_weights() -> None:
    rng = random.Random(3)
    rows = []
    for _ in range(6000):
        raw = [rng.uniform(0.1, 1.0) for _ in range(3)]
        model = tuple(v / sum(raw) for v in raw)
        raw2 = [rng.uniform(0.1, 1.0) for _ in range(3)]
        market = tuple(v / sum(raw2) for v in raw2)
        true = pool(model, market, 0.5, 1.2)  # type: ignore[arg-type]
        y = rng.choices(range(3), weights=true)[0]
        rows.append((model, market, y))
    a, b = fit_weights(rows)  # type: ignore[arg-type]
    assert a == pytest.approx(0.5, abs=0.15)
    assert b == pytest.approx(1.2, abs=0.15)


def test_falls_back_to_market_without_evidence(matches: list[HistoricalMatch]) -> None:
    blend = BlendModel(ConstantBaseline, "blend_constant", min_fit_rows=10**9)
    history = [m for m in matches if m.season < 2021]
    targets = [m for m in matches if m.season == 2021][:5]
    out = blend.predict(history, targets)
    assert out == [market_probs(m) for m in targets]
    assert blend.last_params is None


def test_none_without_market_price(matches: list[HistoricalMatch]) -> None:
    blend = BlendModel(ConstantBaseline, "blend_constant")
    history = [m for m in matches if m.season < 2021]
    target = dataclasses.replace(matches[-1], pre_1x2={})
    assert blend.predict(history, [target]) == [None]
    assert blend.predict(history, []) == []


def test_blend_runs_in_walk_forward(matches: list[HistoricalMatch]) -> None:
    result = run_walk_forward(matches, default_predictors(matches, ["blend_constant"]))
    assert result.rows
    rows = [r for r in result.rows if r.fold == 2022]
    assert rows
    for r in rows:
        assert sum(r.probs["blend_constant"]) == pytest.approx(1.0)


@pytest.mark.parametrize("base", ["elo", "dixon_coles"])
def test_no_leakage_from_future_results(matches: list[HistoricalMatch], base: str) -> None:
    name = f"blend_{base}"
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
        res = run_walk_forward(ms, default_predictors(ms, [name]))
        return {r.match.match_id: r.probs[name] for r in res.rows if r.match.kickoff < cutoff}

    a, b = run(matches), run(tampered)
    assert a
    assert a.keys() == b.keys()
    for key, probs in a.items():
        assert probs == pytest.approx(b[key])


def test_unknown_blend_base_is_rejected(matches: list[HistoricalMatch]) -> None:
    with pytest.raises(ValueError, match="unknown models"):
        default_predictors(matches, ["blend_nonexistent"])


class TestCalibration:
    def test_identity_parameters(self) -> None:
        p = (0.5, 0.3, 0.2)
        assert calibrate(p, (1.0, 0.0, 0.0)) == pytest.approx(p)

    def test_recovers_overconfidence(self) -> None:
        """Outcomes drawn from tempered probabilities: the fit should find t < 1."""
        rng = random.Random(5)
        rows = []
        for _ in range(6000):
            raw = [rng.uniform(0.05, 1.0) ** 3 for _ in range(3)]
            p = tuple(v / sum(raw) for v in raw)
            true = calibrate(p, (0.5, 0.2, 0.0))  # type: ignore[arg-type]
            rows.append((p, rng.choices(range(3), weights=true)[0]))
        t, bd, ba = fit_calibration(rows)  # type: ignore[arg-type]
        assert t == pytest.approx(0.5, abs=0.1)
        assert bd == pytest.approx(0.2, abs=0.15)
        assert ba == pytest.approx(0.0, abs=0.15)

    def test_falls_back_to_raw_model(self, matches: list[HistoricalMatch]) -> None:
        model = CalibratedModel(ConstantBaseline, "calibrated_constant", min_fit_rows=10**9)
        history = [m for m in matches if m.season < 2021]
        targets = [m for m in matches if m.season == 2021][:3]
        assert model.predict(history, targets) == ConstantBaseline().predict(history, targets)

    def test_no_leakage(self, matches: list[HistoricalMatch]) -> None:
        name = "calibrated_elo"
        cutoff = [m for m in matches if m.season == 2022][100].kickoff
        tampered = [
            m if m.kickoff < cutoff else dataclasses.replace(m, home_goals=9, away_goals=0)
            for m in matches
        ]

        def run(ms: list[HistoricalMatch]) -> dict[str, tuple[float, float, float]]:
            res = run_walk_forward(ms, default_predictors(ms, [name]))
            return {r.match.match_id: r.probs[name] for r in res.rows if r.match.kickoff < cutoff}

        a, b = run(matches), run(tampered)
        assert a
        for key, probs in a.items():
            assert probs == pytest.approx(b[key])

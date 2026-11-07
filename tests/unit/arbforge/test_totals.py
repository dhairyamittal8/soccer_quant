from __future__ import annotations

import dataclasses
import math
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.models import HistoricalMatch, load_csvs
from soccer_quant.arbforge.models.synthetic import write_league
from soccer_quant.arbforge.models.totals import (
    ConstantTotals,
    TotalsResult,
    TotalsRow,
    best_soft_totals,
    evaluate_totals,
    market_over,
    replay_totals,
    replay_totals_naive,
    run_totals_walk_forward,
    totals_predictors,
    went_over,
)

D = Decimal
S = ArbForgeSettings()


@pytest.fixture(scope="module")
def matches(tmp_path_factory: pytest.TempPathFactory) -> list[HistoricalMatch]:
    d: Path = tmp_path_factory.mktemp("tot")
    return load_csvs([write_league(d / "E0.csv", seasons=4, teams=12, seed=31)]).matches


def hm(hg: int, ag: int, **kw: object) -> HistoricalMatch:
    return HistoricalMatch(
        "E0", 2023, datetime(2023, 9, 1, tzinfo=UTC), "a", "b", hg, ag, **kw  # type: ignore[arg-type]
    )


def test_went_over_and_market() -> None:
    assert went_over(hm(2, 1))
    assert not went_over(hm(1, 1))
    m = hm(1, 1, pre_ou25={"ps": (D("1.90"), D("1.95"))}, close_ou25={"ps": (D("2.0"), D("1.85"))})
    p = market_over(m)
    assert p is not None
    assert 0.48 < p < 0.52
    close = market_over(m, closing=True)
    assert close is not None
    assert close < p
    assert market_over(hm(1, 1)) is None


def test_best_soft_totals_excludes_reference_books() -> None:
    m = hm(
        1,
        1,
        pre_ou25={
            "ps": (D("3"), D("3")),
            "avg": (D("3"), D("3")),
            "b365": (D("1.9"), D("1.9")),
            "max": (D("2.0"), D("1.85")),
        },
    )
    assert best_soft_totals(m) == [(D("2.0"), "max"), (D("1.9"), "b365")]


def test_parsed_from_csv(matches: list[HistoricalMatch]) -> None:
    m = matches[0]
    assert {"ps", "b365", "max", "avg"} <= set(m.pre_ou25)
    assert {"ps", "b365", "max", "avg"} <= set(m.close_ou25)


def test_constant_baseline() -> None:
    hist = [hm(2, 1), hm(0, 0), hm(3, 0), hm(1, 0)]
    assert ConstantTotals().predict_over(hist, [hm(0, 0)]) == [0.5]
    assert ConstantTotals().predict_over([], [hm(0, 0)]) == [None]


def test_walk_forward_metrics_and_replay(matches: list[HistoricalMatch]) -> None:
    names = ["constant", "market", "poisson", "dixon_coles"]
    result = run_totals_walk_forward(matches, totals_predictors(names))
    assert result.rows
    assert all(0.0 < v < 1.0 for r in result.rows for v in r.p_over.values())
    reports = evaluate_totals(result)
    assert reports["market"].pooled.log_loss < reports["constant"].pooled.log_loss
    assert math.isnan(reports["market"].pooled.rps)
    strat = replay_totals("t", result, "dixon_coles", S)
    for b in strat.bets:
        assert b.sized_on is not None
        assert b.stake <= Decimal("0.05") * b.sized_on
        assert b.book in ("b365", "max")
    naive = replay_totals_naive(result, S)
    assert naive.n_bets == len(result.rows)


@pytest.mark.parametrize("model", ["poisson", "dixon_coles"])
def test_no_leakage_from_future_results(matches: list[HistoricalMatch], model: str) -> None:
    cutoff = [m for m in matches if m.season == 2022][100].kickoff
    tampered = [
        m if m.kickoff < cutoff else dataclasses.replace(m, home_goals=7, away_goals=6)
        for m in matches
    ]

    def run(ms: list[HistoricalMatch]) -> dict[str, float]:
        res = run_totals_walk_forward(ms, totals_predictors([model]))
        return {r.match.match_id: r.p_over[model] for r in res.rows if r.match.kickoff < cutoff}

    a, b = run(matches), run(tampered)
    assert a
    for key, p in a.items():
        assert p == pytest.approx(b[key])


def test_replay_settlement_and_clv() -> None:
    m = hm(
        2,
        1,
        pre_ou25={"ps": (D("1.95"), D("1.95")), "b365": (D("2.30"), D("1.60"))},
        close_ou25={"ps": (D("1.80"), D("2.10"))},
    )
    result = TotalsResult(rows=[TotalsRow(m, 2023, {"x": 0.55})], folds=[2023], model_names=("x",))
    strat = replay_totals("t", result, "x", S)
    (bet,) = strat.bets
    assert bet.outcome == 0  # over
    assert bet.price == D("2.30")
    assert bet.won
    assert bet.clv is not None
    assert bet.clv > 0  # closing moved toward over
    assert strat.final_bankroll == S.bankroll + bet.pnl


def test_unknown_model() -> None:
    with pytest.raises(ValueError, match="unknown totals"):
        totals_predictors(["xgb"])


def test_totals_replay_applies_the_circuit_breaker(matches: list[HistoricalMatch]) -> None:
    """Review 4 #4: live halts totals +EV too, so the replay must as well."""
    from soccer_quant.arbforge.config import ArbForgeSettings
    from soccer_quant.arbforge.models.totals import (
        replay_totals,
        run_totals_walk_forward,
        totals_predictors,
    )

    result = run_totals_walk_forward(matches, totals_predictors(["poisson"]))
    strict = ArbForgeSettings(drawdown_halt_fraction=0.02)
    s = replay_totals("totals_poisson", result, "poisson", strict)
    assert s.halted_flags > 0

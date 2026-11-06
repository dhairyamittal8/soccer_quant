"""Historical replay and the trust gate. See `replay` and `gate`.

`run_backtest` evaluates the requested models walk-forward, replays each one
(and the live scanner's Pinnacle-consensus method, gated as `consensus_ev`)
as a paper-betting strategy with the live sizing rules, and returns a gate
result per strategy. Constant and market baselines are always included.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from soccer_quant.arbforge.backtest.gate import (
    REQUIRED_CHECKS,
    GateResult,
    evaluate_gate,
    record_gate,
)
from soccer_quant.arbforge.backtest.replay import (
    ArbScan,
    BetRecord,
    BookSoftness,
    StrategyResult,
    book_softness,
    historical_arbs,
    line_shopping_value,
    replay_favourite_flat,
    replay_strategy,
)
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.models.history import HistoricalMatch
from soccer_quant.arbforge.models.report import ModelReport, evaluate
from soccer_quant.arbforge.models.walkforward import (
    Probs,
    WalkForwardResult,
    default_predictors,
    run_walk_forward,
)
from soccer_quant.integrations import sportsbet

CONSENSUS_EV = "consensus_ev"
"""Gate name for the live scanner's method, matching `arbforge.__main__.EV_METHOD_NAME`."""

BASELINES = ("constant", "market")


@dataclass(frozen=True, slots=True)
class BacktestReport:
    walk_forward: WalkForwardResult
    model_reports: dict[str, ModelReport]
    strategies: dict[str, StrategyResult]
    baseline: StrategyResult
    gates: dict[str, GateResult]
    arbs: ArbScan
    synthetic: bool
    totals_reports: dict[str, ModelReport] = field(default_factory=dict)
    totals_strategies: dict[str, StrategyResult] = field(default_factory=dict)
    totals_baseline: StrategyResult | None = None
    trials: int = 0
    """Bonferroni trial count used by the gate (this run + earlier versions)."""
    softness: list[BookSoftness] = field(default_factory=list)
    line_shopping: dict[str, float | None] = field(default_factory=dict)
    """Per 1X2 strategy: mean price gain over the median soft book."""


def strategy_names(models: Sequence[str], totals_models: Sequence[str]) -> list[str]:
    """Every strategy a run evaluates (each is one Bonferroni trial)."""
    names = [*models, CONSENSUS_EV]
    if totals_models:
        names += [f"totals_{m}" for m in totals_models] + ["totals_consensus_ev"]
    return names


def strategy_count(models: Sequence[str], totals_models: Sequence[str]) -> int:
    return len(strategy_names(models, totals_models))


def run_backtest(
    matches: Sequence[HistoricalMatch],
    settings: ArbForgeSettings,
    *,
    models: Sequence[str] = (
        "elo",
        "poisson",
        "dixon_coles",
        "lightgbm",
        "blend_elo",
        "blend_dixon_coles",
    ),
    min_train_seasons: int = 2,
    min_bets: int = 100,
    synthetic: bool = False,
    on_block: Callable[[int, int], None] | None = None,
    totals_models: Sequence[str] = ("poisson", "dixon_coles"),
    cache_dir: Path | None = None,
    prior_trials: int = 0,
) -> BacktestReport:
    """`prior_trials`: distinct strategy/code versions evaluated in earlier
    runs (see `trials.prior_trials`), added to this run's Bonferroni count."""
    names = list(dict.fromkeys([*BASELINES, *models]))
    extra = None
    if any(n.startswith(sportsbet.PREFIX) for n in names):
        extra = sportsbet.predictor_factories(matches)
    from soccer_quant.arbforge.models.cache import cached_walk_forward

    wf, _hit = cached_walk_forward(
        cache_dir,
        matches,
        names,
        min_train_seasons,
        lambda: run_walk_forward(
            matches,
            default_predictors(matches, names, extra),
            min_train_seasons=min_train_seasons,
            on_block=on_block,
        ),
    )
    reports = evaluate(wf)
    by_id = {r.match.match_id: r for r in wf.rows}
    test_matches = [r.match for r in wf.rows]

    def source(model: str) -> Callable[[HistoricalMatch], Probs | None]:
        def probs(m: HistoricalMatch) -> Probs | None:
            row = by_id.get(m.match_id)
            return row.probs[model] if row else None

        return probs

    baseline = replay_favourite_flat(test_matches, settings)
    strategies: dict[str, StrategyResult] = {}
    gates: dict[str, GateResult] = {}
    trials = prior_trials + strategy_count(models, totals_models)
    for model in [*models, CONSENSUS_EV]:
        prob_key = "market" if model == CONSENSUS_EV else model
        strategies[model] = replay_strategy(model, test_matches, source(prob_key), settings)
        gate = evaluate_gate(
            prob_key,
            reports,
            strategies[model],
            baseline,
            min_bets=min_bets,
            synthetic=synthetic,
            trials=trials,
        )
        gates[model] = GateResult(
            model=model, passed=gate.passed, checks=gate.checks, details=gate.details
        )
    totals_reports, totals_strategies, totals_baseline = _run_totals(
        matches, settings, totals_models, min_train_seasons, min_bets, synthetic, gates, trials
    )
    return BacktestReport(
        trials=trials,
        totals_reports=totals_reports,
        totals_strategies=totals_strategies,
        totals_baseline=totals_baseline,
        softness=book_softness(test_matches),
        line_shopping={
            n: line_shopping_value(s.bets, test_matches)
            for n, s in [*strategies.items(), (baseline.name, baseline)]
        },
        walk_forward=wf,
        model_reports=reports,
        strategies=strategies,
        baseline=baseline,
        gates=gates,
        arbs=historical_arbs(test_matches, settings),
        synthetic=synthetic,
    )


def _run_totals(
    matches: Sequence[HistoricalMatch],
    settings: ArbForgeSettings,
    models: Sequence[str],
    min_train_seasons: int,
    min_bets: int,
    synthetic: bool,
    gates: dict[str, GateResult],
    trials: int,
) -> tuple[dict[str, ModelReport], dict[str, StrategyResult], StrategyResult | None]:
    """Over/Under 2.5 walk-forward, replay, and gate. Gate names are prefixed
    `totals_`, so `consensus_ev` (1X2) and `totals_consensus_ev` are distinct."""
    from soccer_quant.arbforge.models import totals  # lazy: avoids an import cycle

    if not models:
        return {}, {}, None
    names = list(dict.fromkeys([*BASELINES, *models]))
    result = totals.run_totals_walk_forward(
        matches, totals.totals_predictors(names), min_train_seasons=min_train_seasons
    )
    if not result.rows:
        return {}, {}, None
    reports = totals.evaluate_totals(result)
    baseline = totals.replay_totals_naive(result, settings)
    strategies: dict[str, StrategyResult] = {}
    for model in [*models, CONSENSUS_EV]:
        key = "market" if model == CONSENSUS_EV else model
        name = f"totals_{model}"
        strategies[name] = totals.replay_totals(name, result, key, settings)
        g = evaluate_gate(
            key,
            reports,
            strategies[name],
            baseline,
            min_bets=min_bets,
            synthetic=synthetic,
            trials=trials,
        )
        gates[name] = GateResult(model=name, passed=g.passed, checks=g.checks, details=g.details)
    return reports, strategies, baseline


__all__ = [
    "BASELINES",
    "CONSENSUS_EV",
    "REQUIRED_CHECKS",
    "ArbScan",
    "BacktestReport",
    "BetRecord",
    "BookSoftness",
    "GateResult",
    "StrategyResult",
    "book_softness",
    "evaluate_gate",
    "historical_arbs",
    "record_gate",
    "replay_favourite_flat",
    "replay_strategy",
    "run_backtest",
    "strategy_names",
]

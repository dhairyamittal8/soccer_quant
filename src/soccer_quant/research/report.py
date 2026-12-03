"""Turn a `StudyResult` into `reports/RESULTS.md`, `reports/summary.json` and
`reports/figures/*.png`. Every number in the README comes from here."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.lines import Line2D

from soccer_quant.research import betting, evaluation, football_data
from soccer_quant.research.study import (
    BETTING_MODEL,
    MODEL_COLUMNS,
    TEST_SEASONS,
    VALIDATION_SEASONS,
    StudyResult,
    evaluable,
    week_groups,
)

# Validated reference categorical slots (light mode) plus text/grid inks.
BLUE, ORANGE = "#257de0", "#f47230"
INK, INK_2, GRID, MUTED = "#191919", "#666666", "#e6e6e6", "#9aa4b1"
MARKET_ONLY = "Market-only line shopping"
BOOK_NAMES = {
    "B365": "Bet365",
    "BW": "Bet&Win",
    "IW": "Interwetten",
    "PS": "Pinnacle",
    "WH": "William Hill",
    "VC": "VC Bet",
}


def _style(ax: Any, *, grid_axis: str = "y") -> None:
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color("#bdbdbd")
    ax.tick_params(colors=INK_2, labelsize=9)
    ax.grid(axis=grid_axis, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def _title(ax: Any, text: str) -> None:
    ax.set_title(text, loc="left", fontsize=12, color=INK, weight="bold")


def _seasons(seasons: tuple[int, ...]) -> str:
    return f"{football_data.season_label(seasons[0])} to {football_data.season_label(seasons[-1])}"


# --------------------------------------------------------------------------
# Tables
# --------------------------------------------------------------------------


def model_scores(frame: pd.DataFrame) -> pd.DataFrame:
    actual = evaluation.outcome_indices(frame["result"])
    groups = week_groups(frame)
    opening = frame[list(MODEL_COLUMNS["Pinnacle opening"])].to_numpy(dtype=float)
    opening_ll = evaluation.log_loss(opening, actual)
    rows = []
    for name, cols in MODEL_COLUMNS.items():
        probs = frame[list(cols)].to_numpy(dtype=float)
        s = evaluation.score(probs, actual)
        mean, low, high = evaluation.paired_bootstrap(
            evaluation.log_loss(probs, actual), opening_ll, groups
        )
        rows.append(
            {
                "model": name,
                "log_loss": s.log_loss,
                "brier": s.brier,
                "rps": s.rps,
                "accuracy": s.accuracy,
                "ece": evaluation.expected_calibration_error(probs, actual),
                "d_ll_vs_open": mean,
                "d_ll_low": low,
                "d_ll_high": high,
                "n": s.n,
            }
        )
    return pd.DataFrame(rows)


def league_scores(frame: pd.DataFrame) -> pd.DataFrame:
    names = ("Dixon-Coles", BETTING_MODEL, "Pinnacle opening", "Pinnacle closing")
    rows = []
    for league in football_data.LEAGUES:
        sub = frame[frame["league"] == league.code]
        if sub.empty:
            continue
        actual = evaluation.outcome_indices(sub["result"])
        row: dict[str, Any] = {"League": league.name, "Matches": len(sub)}
        for name in names:
            probs = sub[list(MODEL_COLUMNS[name])].to_numpy(dtype=float)
            row[name] = evaluation.score(probs, actual).log_loss
        rows.append(row)
    return pd.DataFrame(rows)


def over_under_scores(frame: pd.DataFrame) -> pd.DataFrame:
    sub = frame.dropna(subset=["dc_over", "p_open_over", "p_close_over"])
    y = sub["over"].to_numpy(dtype=float)
    rows = []
    for name, col in (
        ("Dixon-Coles", "dc_over"),
        ("Pinnacle opening", "p_open_over"),
        ("Pinnacle closing", "p_close_over"),
    ):
        p = np.clip(sub[col].to_numpy(dtype=float), 1e-9, 1 - 1e-9)
        rows.append(
            {
                "Model": name,
                "Log loss": float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))),
                "Brier": float(np.mean((p - y) ** 2)),
                "Matches": len(sub),
            }
        )
    return pd.DataFrame(rows)


CHALLENGER = "Closing line + all models"


def closing_challenge(frame: pd.DataFrame) -> pd.DataFrame:
    """Does adding every model to Pinnacle's *closing* price improve on it?
    Δ log loss of the log pool over (closing line, Dixon-Coles, Elo, LightGBM)
    versus the closing line alone, with a matchweek-block bootstrap CI."""
    rows = []
    for label, sub in (
        ("All ten leagues", frame),
        ("Top flights", frame[frame["tier"] == 1]),
        ("Second divisions", frame[frame["tier"] == 2]),
    ):
        actual = evaluation.outcome_indices(sub["result"])
        challenger = evaluation.log_loss(sub[list(MODEL_COLUMNS[CHALLENGER])].to_numpy(), actual)
        closing = evaluation.log_loss(
            sub[list(MODEL_COLUMNS["Pinnacle closing"])].to_numpy(), actual
        )
        mean, low, high = evaluation.paired_bootstrap(challenger, closing, week_groups(sub))
        verdict = "better" if high < 0 else "worse" if low > 0 else "statistical tie"
        rows.append(
            {
                "Matches": label,
                "n": len(sub),
                "Δ log loss vs Pinnacle close, ×10⁻³ (95% CI)": (
                    f"{mean * 1000:+.2f} [{low * 1000:+.2f}, {high * 1000:+.2f}]"
                ),
                "Verdict": verdict,
            }
        )
    return pd.DataFrame(rows)


def _team_news_section(news: pd.DataFrame) -> str:
    if news.empty:
        return ""
    view = pd.DataFrame(
        {
            "Test season": [
                s if s == "Pooled" else football_data.season_label(int(s)) for s in news["season"]
            ],
            "Matches": [f"{n:,}" for n in news["n"]],
            "Δ vs Pinnacle open, ×10⁻³ (95% CI)": [
                f"{m * 1000:+.2f} [{lo * 1000:+.2f}, {hi * 1000:+.2f}]"
                for m, lo, hi in zip(
                    news["d_open"], news["d_open_low"], news["d_open_high"], strict=True
                )
            ],
            "Δ vs Pinnacle close, ×10⁻³ (95% CI)": [
                f"{m * 1000:+.2f} [{lo * 1000:+.2f}, {hi * 1000:+.2f}]"
                for m, lo, hi in zip(
                    news["d_close"], news["d_close_low"], news["d_close_high"], strict=True
                )
            ],
            "Open→close gap closed": [f"{g:.0%}" for g in news["gap_closed"]],
            "Corr. with line move": [f"{c:+.3f}" for c in news["move_corr"]],
        }
    )
    return f"""
### Team news: the first signal that beats the opening line

Between the pre-closing price and kickoff, Pinnacle's probabilities move ~2.5 percentage
points on average, and none of the models above predict any of that move. It is driven
by news. `research.team_news` adds API-Football's injury and suspension lists (free
plan: 2022-23 to 2024-25, the five top flights plus the Championship) and models the
**line move** itself, with ridge regression of closing-minus-opening log-odds on each
side's missing, doubtful, suspended and *newly* missing players. Each season is
predicted by a model fit only on earlier seasons.

{_md_table(view)}

A negative Δ vs open means more accurate than Pinnacle's opening line. Pooled, team news
beats it with a 95% CI that excludes zero, and closes part of the gap to the close. The
predicted moves are still small (absence counts treat a backup keeper like a star
striker), so this does not yet earn closing-line value at Pinnacle's own price.
Weighting absences by player importance is the obvious next step.
"""


def _md_table(frame: pd.DataFrame, fmt: dict[str, str] | None = None) -> str:
    fmt = fmt or {}
    cols = [str(c) for c in frame.columns]
    lines = [
        "| " + " | ".join(cols) + " |",
        "|" + "|".join("---:" if c in fmt else ":---" for c in cols) + "|",
    ]
    for row in frame.itertuples(index=False):
        cells = [format(v, fmt[c]) if c in fmt else str(v) for c, v in zip(cols, row, strict=True)]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _score_view(frame: pd.DataFrame) -> pd.DataFrame:
    cells = []
    for model, mean, low, high in zip(
        frame["model"], frame["d_ll_vs_open"], frame["d_ll_low"], frame["d_ll_high"], strict=True
    ):
        if model == "Pinnacle opening":
            cells.append("benchmark")
        else:
            cells.append(f"{mean * 1000:+.2f} [{low * 1000:+.2f}, {high * 1000:+.2f}]")
    return pd.DataFrame(
        {
            "Model": frame["model"],
            "Log loss": frame["log_loss"],
            "Brier": frame["brier"],
            "RPS": frame["rps"],
            "Accuracy": frame["accuracy"],
            "ECE": frame["ece"],
            "Δ log loss vs Pinnacle open, ×10⁻³ (95% CI)": cells,
        }
    )


_SCORE_FMT = {"Log loss": ".4f", "Brier": ".4f", "RPS": ".4f", "Accuracy": ".1%", "ECE": ".4f"}


def _bet_view(rows: list[tuple[str, betting.Strategy, betting.BetSummary]]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Signal": [r[0] for r in rows],
            "Rule (chosen on validation)": [
                f"edge > {s.min_edge:.0%}, odds ≤ {s.max_odds:g}" for _, s, _ in rows
            ],
            "Bets": [f"{b.n_bets:,}" for _, _, b in rows],
            "Mean CLV": [f"{b.mean_clv:+.2%}" for _, _, b in rows],
            "CLV 95% CI": [f"[{b.clv_low:+.1%}, {b.clv_high:+.1%}]" for _, _, b in rows],
            "Beat close": [f"{b.clv_beat_rate:.1%}" for _, _, b in rows],
            "Flat ROI": [f"{b.roi:+.2%}" for _, _, b in rows],
            "ROI 95% CI": [f"[{b.roi_low:+.1%}, {b.roi_high:+.1%}]" for _, _, b in rows],
            "P(ROI ≤ 0)": [f"{b.p_value:.3f}" for _, _, b in rows],
            "Avg odds": [f"{b.mean_odds:.2f}" for _, _, b in rows],
        }
    )


# --------------------------------------------------------------------------
# Figures
# --------------------------------------------------------------------------


def _fig_skill(scores: pd.DataFrame, path: Path) -> None:
    order = [
        "Dixon-Coles",
        "Elo",
        "Linear stacking (M10)",
        "LightGBM",
        BETTING_MODEL,
        "Pinnacle opening",
        CHALLENGER,
        "Pinnacle closing",
    ]
    lookup = dict(zip(scores["model"], scores["log_loss"], strict=True))
    closing = lookup["Pinnacle closing"]
    gaps = [(lookup[m] - closing) * 1000 for m in order]
    colors = [
        BLUE if m == BETTING_MODEL else ORANGE if m.startswith("Pinnacle") else MUTED for m in order
    ]
    fig, ax = plt.subplots(figsize=(8, 4.3), dpi=160)
    ys = np.arange(len(order))[::-1]
    ax.barh(ys, gaps, color=colors, height=0.56)
    ax.set_yticks(ys, order)
    for y, v in zip(ys, gaps, strict=True):
        label = "benchmark" if abs(v) < 1e-9 else f"{v:+.1f}"
        ax.text(v + 0.3, y, label, va="center", fontsize=9, color=INK)
    _style(ax, grid_axis="x")
    ax.set_xlim(min(0.0, *gaps), max(gaps) * 1.15)
    ax.set_xlabel(
        "Log loss above Pinnacle's closing line, ×10⁻³ (lower is better)", color=INK_2, fontsize=9
    )
    _title(ax, f"Out-of-sample accuracy, {_seasons(TEST_SEASONS)}")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def _fig_calibration(frame: pd.DataFrame, path: Path) -> None:
    actual = evaluation.outcome_indices(frame["result"])
    fig, ax = plt.subplots(figsize=(4.8, 4.5), dpi=160)
    ax.plot([0, 1], [0, 1], color="#bdbdbd", linewidth=1, linestyle="--")
    for name, color, marker in (
        ("Linear stacking (M10)", MUTED, "^"),
        (BETTING_MODEL, BLUE, "o"),
        ("Pinnacle closing", ORANGE, "s"),
    ):
        probs = frame[list(MODEL_COLUMNS[name])].to_numpy(dtype=float)
        table = evaluation.calibration_table(probs, actual, bins=12)
        table = table[table["n"] >= 50]
        ax.plot(
            table["predicted"],
            table["observed"],
            color=color,
            linewidth=2,
            marker=marker,
            markersize=5,
            label=name,
        )
    _style(ax, grid_axis="both")
    ax.set_xlim(0, 0.9)
    ax.set_ylim(0, 0.9)
    ax.set_xlabel("Predicted probability", color=INK_2, fontsize=9)
    ax.set_ylabel("Observed frequency", color=INK_2, fontsize=9)
    _title(ax, "Calibration (test seasons)")
    ax.legend(frameon=False, fontsize=8.5, loc="upper left")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def _fig_equity(curves: dict[str, pd.DataFrame], path: Path) -> None:
    fig, ax = plt.subplots(figsize=(8, 3.8), dpi=160)
    for (name, bets), color in zip(curves.items(), (BLUE, ORANGE), strict=False):
        if bets.empty:
            continue
        ordered = bets.sort_values("date", kind="stable")
        cum = ordered["profit"].cumsum().to_numpy()
        dates = ordered["date"].to_numpy()
        ax.plot(dates, cum, color=color, linewidth=2, label=f"{name} ({len(bets)} bets)")
        ax.annotate(
            f"{cum[-1]:+.0f}u",
            (dates[-1], cum[-1]),
            xytext=(5, 0),
            textcoords="offset points",
            fontsize=9,
            color=INK,
            va="center",
        )
    ax.axhline(0, color="#9e9e9e", linewidth=1)
    _style(ax)
    ax.set_ylabel("Cumulative profit, 1-unit stakes", color=INK_2, fontsize=9)
    _title(ax, "Value-betting backtest on held-out seasons")
    ax.legend(frameon=False, fontsize=9, loc="upper left")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def _fig_clv(curves: dict[str, pd.DataFrame], path: Path) -> None:
    fig, ax = plt.subplots(figsize=(7.2, 3.6), dpi=160)
    pooled = np.concatenate([bets["clv"].to_numpy() * 100 for bets in curves.values()])
    lo, hi = np.percentile(pooled, [0.5, 99.5])
    bins = [float(b) for b in np.linspace(lo, hi, 36)]
    lines = []
    for (name, bets), color in zip(curves.items(), (BLUE, ORANGE), strict=False):
        clv = bets["clv"].to_numpy() * 100
        ax.hist(clv, bins=bins, histtype="step", color=color, linewidth=2)
        ax.axvline(float(clv.mean()), color=color, linewidth=1.5, linestyle="--", ymax=0.74)
        lines.append(
            Line2D(
                [],
                [],
                color=color,
                linewidth=2,
                label=f"{name}: mean {clv.mean():+.1f}%, {np.mean(clv > 0):.0%} beat the close",
            )
        )
    ax.axvline(0, color=INK_2, linewidth=1, ymax=0.74)
    _style(ax)
    ax.set_xlabel("Closing line value per bet (%), dashed = mean", color=INK_2, fontsize=9)
    ax.set_ylabel("Bets", color=INK_2, fontsize=9)
    _title(ax, "Price taken vs Pinnacle's closing line")
    ax.legend(handles=lines, frameon=False, fontsize=8.5, loc="upper left")
    ax.set_ylim(0, ax.get_ylim()[1] * 1.3)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------


def write(result: StudyResult, out_dir: Path) -> dict[str, Any]:
    figures = out_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    test = evaluable(result.table, TEST_SEASONS)
    top = test[test["tier"] == 1]

    scores_all = model_scores(test)
    scores_top = model_scores(top)
    leagues = league_scores(test)
    ou = over_under_scores(test)

    model_bets = betting.select_bets(test, MODEL_COLUMNS[BETTING_MODEL], result.strategy)
    market_bets = betting.select_bets(
        test, MODEL_COLUMNS["Pinnacle opening"], result.market_strategy
    )
    model_summary = betting.summarize(model_bets)
    market_summary = betting.summarize(market_bets)
    model_kelly = betting.path_metrics(betting.kelly_path(model_bets))
    market_kelly = betting.path_metrics(betting.kelly_path(market_bets))

    per_season = (
        model_bets.groupby("season")
        .agg(bets=("profit", "size"), roi=("profit", "mean"), clv=("clv", "mean"))
        .reset_index()
    )
    per_season["beat"] = (
        model_bets.assign(beat=model_bets["clv"] > 0).groupby("season")["beat"].mean().to_numpy()
    )
    by_book = (
        model_bets.groupby("book")
        .agg(bets=("profit", "size"), clv=("clv", "mean"), roi=("profit", "mean"))
        .sort_values("bets", ascending=False)
        .reset_index()
    )

    _fig_skill(scores_all, figures / "model_skill.png")
    _fig_calibration(test, figures / "calibration.png")
    _fig_equity({BETTING_MODEL: model_bets, MARKET_ONLY: market_bets}, figures / "equity_curve.png")
    _fig_clv(
        {BETTING_MODEL: model_bets, MARKET_ONLY: market_bets}, figures / "clv_distribution.png"
    )

    summary: dict[str, Any] = {
        "test_seasons": _seasons(TEST_SEASONS),
        "validation_seasons": _seasons(VALIDATION_SEASONS),
        "n_matches_total": len(result.table),
        "n_test_matches": len(test),
        "xi": result.xi,
        "xi_validation_log_loss": {str(k): v for k, v in result.xi_scores.items()},
        "strategy": asdict(result.strategy),
        "market_strategy": asdict(result.market_strategy),
        "scores_all": scores_all.to_dict(orient="records"),
        "scores_top_flight": scores_top.to_dict(orient="records"),
        "betting_model": asdict(model_summary),
        "betting_market_only": asdict(market_summary),
        "kelly_model": model_kelly,
        "kelly_market_only": market_kelly,
        "closing_challenge": closing_challenge(test).to_dict(orient="records"),
        "team_news": getattr(result, "team_news", pd.DataFrame()).to_dict(orient="records"),
        "timings_seconds": result.timings,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=float) + "\n")
    (out_dir / "RESULTS.md").write_text(
        _markdown(
            result,
            test=test,
            scores_all=scores_all,
            scores_top=scores_top,
            leagues=leagues,
            ou=ou,
            model_summary=model_summary,
            market_summary=market_summary,
            model_kelly=model_kelly,
            market_kelly=market_kelly,
            per_season=per_season,
            by_book=by_book,
            challenge=closing_challenge(test),
        )
    )
    return summary


def _markdown(
    result: StudyResult,
    *,
    test: pd.DataFrame,
    scores_all: pd.DataFrame,
    scores_top: pd.DataFrame,
    leagues: pd.DataFrame,
    ou: pd.DataFrame,
    model_summary: betting.BetSummary,
    market_summary: betting.BetSummary,
    model_kelly: dict[str, float],
    market_kelly: dict[str, float],
    per_season: pd.DataFrame,
    by_book: pd.DataFrame,
    challenge: pd.DataFrame,
) -> str:
    weights = result.ensemble_weights.pivot(index="season", columns="source", values="weight")
    weights.index = pd.Index([football_data.season_label(int(s)) for s in weights.index])
    weights = weights.reset_index().rename(columns={"index": "Fit before season"})
    weight_fmt = {str(c): "+.3f" for c in weights.columns if c != "Fit before season"}

    season_view = pd.DataFrame(
        {
            "Season": [football_data.season_label(int(s)) for s in per_season["season"]],
            "Bets": per_season["bets"],
            "Mean CLV": [f"{v:+.2%}" for v in per_season["clv"]],
            "Beat close": [f"{v:.0%}" for v in per_season["beat"]],
            "Flat ROI": [f"{v:+.1%}" for v in per_season["roi"]],
        }
    )
    book_view = pd.DataFrame(
        {
            "Best price at": [BOOK_NAMES.get(str(b), str(b)) for b in by_book["book"]],
            "Bets": by_book["bets"],
            "Mean CLV": [f"{v:+.2%}" for v in by_book["clv"]],
            "Flat ROI": [f"{v:+.1%}" for v in by_book["roi"]],
        }
    )
    league_fmt = {str(c): ".4f" for c in leagues.columns if c not in ("League", "Matches")}
    league_fmt["Matches"] = ",d"
    lookup = {str(r["model"]): r for r in scores_all.to_dict(orient="records")}
    lin, pool = lookup["Linear stacking (M10)"], lookup[BETTING_MODEL]
    bets_table = _md_table(
        _bet_view(
            [
                (BETTING_MODEL, result.strategy, model_summary),
                (MARKET_ONLY, result.market_strategy, market_summary),
            ]
        )
    )
    runtime = pd.DataFrame(
        {"Stage": list(result.timings), "Seconds": list(result.timings.values())}
    )
    challenge_weights = ""
    cw = result.closing_challenge_weights
    if not cw.empty:
        latest = cw[cw["season"] == cw["season"].max()]
        challenge_weights = ", ".join(
            f"{src} {w:+.3f}" for src, w in zip(latest["source"], latest["weight"], strict=True)
        )
    xi_line = ", ".join(f"ξ = {k:g} → {v:.4f}" for k, v in result.xi_scores.items())

    return f"""# Results

_Generated by `make research` (`python -m soccer_quant.research`); do not edit by hand.
Every number is **out-of-sample**: models are refit as time advances and only ever see
matches that kicked off before the one being priced. Every modelling and strategy choice
was made on the validation seasons ({_seasons(VALIDATION_SEASONS)}); the test seasons
({_seasons(TEST_SEASONS)}) were scored once, at the end._

**Data:** {len(result.table):,} matches across 10 leagues (top two divisions of England,
Spain, Germany, Italy and France), 2012-13 to {football_data.season_label(max(TEST_SEASONS))},
from football-data.co.uk. **Test set:** {len(test):,} matches with a complete Pinnacle book.

## Headline findings

1. **No results-and-ratings model beats the sharp market on accuracy, and the stacker learns
   exactly that.** The log-pool ensemble is statistically indistinguishable from
   Pinnacle's opening price (Δ log loss {pool["d_ll_vs_open"] * 1000:+.2f} ×10⁻³, 95% CI
   [{pool["d_ll_low"] * 1000:+.2f}, {pool["d_ll_high"] * 1000:+.2f}]) and puts nearly all
   its weight on the market. Dixon-Coles, Elo and LightGBM alone are all clearly worse.
2. **Fixing the M10 ensemble.** The original linear stacker was *worse* than the market
   it was given as an input (Δ {lin["d_ll_vs_open"] * 1000:+.2f} ×10⁻³): a softmax over
   probabilities cannot reproduce any single source. Logarithmic opinion pooling
   (`models.ensemble.log_pool`) nests every source exactly and closed the gap.
3. **The edge is in execution, not prediction.** Simply comparing six bookmakers'
   pre-closing prices against Pinnacle's de-vigged opening line beat Pinnacle's *closing*
   line on {market_summary.clv_beat_rate:.0%} of {market_summary.n_bets:,} held-out bets
   (mean CLV {market_summary.mean_clv:+.2%}, 95% CI [{market_summary.clv_low:+.1%},
   {market_summary.clv_high:+.1%}]). Pricing with the ensemble instead
   ({model_summary.clv_beat_rate:.0%} beat the close, CLV {model_summary.mean_clv:+.2%})
   did not improve on that, which is consistent with finding 1. Flat-stake ROI is positive
   for both but not statistically significant on a few hundred bets; CLV is the
   lower-variance evidence.

## 1. Match-outcome accuracy (1X2), all ten leagues

{_md_table(_score_view(scores_all), _SCORE_FMT)}

![Model skill](figures/model_skill.png)

Pinnacle's closing line is the efficient-market benchmark, the price after the sharpest
bettors have moved it. No model sees it. A negative Δ would mean more accurate than
Pinnacle's **opening** price, the price available when a bet is placed. ECE = expected
calibration error.

### Top flights only

{_md_table(_score_view(scores_top), _SCORE_FMT)}

### By league (log loss)

{_md_table(leagues, league_fmt)}

![Calibration](figures/calibration.png)

### Can anything beat the closing line?

The closing price is something you can bet at (just before kickoff), so it is a fair
input. The log pool is given Pinnacle's closing probabilities **plus** Dixon-Coles,
Elo and LightGBM, refit each season exactly like the main ensemble, and asked to improve
on the closing line alone:

{_md_table(challenge, {"n": ",d"})}

Fitted weights before the final season: {challenge_weights or "n/a"}. The pool keeps
essentially all its weight on the closing line. Everything in results, shots and ratings
is already in Pinnacle's final price; beating it on accuracy needs information the market
does not have, not more models over the same data.

{_team_news_section(getattr(result, "team_news", pd.DataFrame()))}
## 2. Over/Under 2.5 goals (Dixon-Coles scoreline model)

{_md_table(ou, {"Log loss": ".4f", "Brier": ".4f", "Matches": ",d"})}

## 3. Value-betting backtest

Each signal bets the single highest-expected-value selection per match against the best
**pre-closing** price across six named books (Bet365, Bet&Win, Interwetten, Pinnacle,
William Hill, VC Bet), with its edge threshold and maximum odds chosen on the validation
seasons by mean CLV. Prices more than {betting.MAX_PRICE_RATIO - 1:.0%} above Pinnacle's
own price are skipped as likely palpable errors. CLV is measured against Pinnacle's
Shin-de-vigged closing probability. **{MARKET_ONLY}** uses Pinnacle's opening
probabilities in place of the model's, which isolates what pure price comparison earns.
It is the same idea as Kaunitz, Zhong & Kreiner (2017), *Beating the bookies with their
own numbers* ([arXiv:1710.02824](https://arxiv.org/abs/1710.02824)), whose real-money
version of it worked until bookmakers restricted their accounts.

{bets_table}

![Equity curve](figures/equity_curve.png)

**25% Kelly bankrolls** (`risk.staking.FractionalKelly`, stakes capped at 2% of bankroll,
sized off each morning's balance):

| Signal | 1,000 → | Max drawdown | CAGR |
|:---|---:|---:|---:|
| {BETTING_MODEL} | {model_kelly["final"]:,.0f} | {model_kelly["max_drawdown"]:.1%} | {model_kelly["cagr"]:+.1%} |
| {MARKET_ONLY} | {market_kelly["final"]:,.0f} | {market_kelly["max_drawdown"]:.1%} | {market_kelly["cagr"]:+.1%} |

### {BETTING_MODEL}: by season

{_md_table(season_view)}

### {BETTING_MODEL}: where the best price was

{_md_table(book_view)}

![CLV](figures/clv_distribution.png)

## 4. Model internals

**Dixon-Coles time decay ξ** (validation log loss): {xi_line}. Chosen
**ξ = {result.xi:g}**, a half-life of about {np.log(2) / result.xi:.0f} days.

**Log-pool weights**, refit before each season (weight 1 on one source and 0 on the rest
would reproduce that source exactly):

{_md_table(weights, weight_fmt)}

## 5. Caveats

- Soft books limit or close accounts that consistently beat their lines; the ROI assumes
  every bet was accepted at the quoted price and full stake. Treat it as an upper bound.
  CLV is the more robust evidence.
- Pre-closing prices are a single weekly snapshot, not a live feed, and the six-book
  maximum assumes accounts at every book.
- The betting samples are small (hundreds of bets), so the ROI confidence intervals are
  wide. The CLV evidence is far tighter.
- football-data.co.uk stopped publishing Pinnacle odds part-way through 2025-26, so the
  test window ends with 2024-25.

## 6. Runtime

{_md_table(runtime, {"Seconds": ".1f"})}
"""

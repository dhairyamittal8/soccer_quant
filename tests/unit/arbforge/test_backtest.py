from __future__ import annotations

import dataclasses
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from soccer_quant.arbforge import db
from soccer_quant.arbforge.__main__ import EV_METHOD_NAME, gate_passed
from soccer_quant.arbforge.backtest import (
    CONSENSUS_EV,
    REQUIRED_CHECKS,
    GateResult,
    StrategyResult,
    evaluate_gate,
    historical_arbs,
    record_gate,
    replay_favourite_flat,
    replay_strategy,
    run_backtest,
)
from soccer_quant.arbforge.backtest.__main__ import main
from soccer_quant.arbforge.backtest.gate import clv_t_test
from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.models import HistoricalMatch, load_csvs
from soccer_quant.arbforge.models.report import Metrics, ModelReport
from soccer_quant.arbforge.models.synthetic import write_league

D = Decimal
S = ArbForgeSettings()
T0 = datetime(2023, 8, 1, 14, tzinfo=UTC)


def hm(
    i: int,
    hg: int,
    ag: int,
    soft: tuple[str, str, str] = ("2.50", "3.40", "3.00"),
    ps: tuple[str, str, str] = ("2.30", "3.40", "3.30"),
    psc: tuple[str, str, str] | None = ("2.20", "3.50", "3.50"),
) -> HistoricalMatch:
    t = tuple(D(x) for x in soft)
    p = tuple(D(x) for x in ps)
    close = {"ps": tuple(D(x) for x in psc)} if psc else {}
    return HistoricalMatch(
        league="E0",
        season=2023,
        kickoff=T0 + timedelta(days=i),
        home=f"H{i}",
        away=f"A{i}",
        home_goals=hg,
        away_goals=ag,
        pre_1x2={"b365": t, "ps": p},  # type: ignore[dict-item]
        close_1x2={"b365": t, **close},  # type: ignore[dict-item]
    )


class TestReplay:
    def test_bets_highest_ev_outcome_and_settles(self) -> None:
        m = hm(0, 2, 0)
        r = replay_strategy("x", [m], lambda _: (0.50, 0.25, 0.25), S)
        (bet,) = r.bets
        assert bet.outcome == 0
        assert bet.price == D("2.50")
        assert bet.book == "b365"
        # f* = 0.25/1.5; quarter Kelly = $4.17 -> floored to $4.00
        assert bet.stake == D("4.00")
        assert bet.won
        assert bet.pnl == D("6.0000")
        assert r.final_bankroll == D("106.0000")
        # CLV vs Pinnacle no-vig close at the bet price is positive here.
        assert bet.clv is not None
        assert bet.clv > 0
        assert bet.price_clv == pytest.approx(0.0)
        assert r.roi == pytest.approx(1.5)

    def test_pinnacle_is_never_the_bet_book(self) -> None:
        m = hm(0, 2, 0, soft=("1.50", "3.00", "5.00"), ps=("9.00", "9.00", "9.00"))
        r = replay_strategy("x", [m], lambda _: (0.80, 0.10, 0.10), S)
        assert all(b.book != "ps" for b in r.bets)

    def test_no_bet_below_threshold_and_zero_stake_counted(self) -> None:
        none = replay_strategy("x", [hm(0, 1, 0)], lambda _: (0.39, 0.28, 0.31), S)
        assert none.n_bets == 0
        assert none.flagged_zero_stake == 0
        tiny = replay_strategy("x", [hm(0, 1, 0)], lambda _: (0.41, 0.28, 0.31), S)
        assert tiny.n_bets == 0
        assert tiny.flagged_zero_stake == 1

    def test_missing_probability_or_prices_skip(self) -> None:
        m = hm(0, 1, 0)
        assert replay_strategy("x", [m], lambda _: None, S).n_bets == 0
        bare = HistoricalMatch("E0", 2023, T0, "a", "b", 1, 0)
        assert replay_strategy("x", [bare], lambda _: (0.9, 0.05, 0.05), S).n_bets == 0

    def test_ruin_stops_betting(self) -> None:
        # Full Kelly, no cap: f* = (0.9*2.5-1)/1.5 = 0.83 -> $1.66 -> floored $1.50.
        settings = ArbForgeSettings(
            bankroll=D("2.00"), max_bet_fraction=1.0, kelly_fraction=1.0, max_open_fraction=1.0
        )
        ms = [hm(i, 0, 2) for i in range(5)]
        r = replay_strategy("x", ms, lambda _: (0.9, 0.05, 0.05), settings)
        assert r.ruined
        assert r.n_bets == 1
        assert r.final_bankroll == D("0.50")
        assert r.max_drawdown == pytest.approx(0.75)

    def test_summary_and_bootstrap(self) -> None:
        ms = [hm(i, 2 if i % 2 else 0, 1) for i in range(30)]
        r = replay_strategy("x", ms, lambda _: (0.50, 0.25, 0.25), S)
        ci = r.roi_interval(reps=500)
        assert ci is not None
        assert ci[0] <= (r.roi or 0) <= ci[1]
        s = r.summary()
        assert s["n_bets"] == 30
        assert StrategyResult("e", D(100)).roi_interval() is None
        assert StrategyResult("e", D(100)).summary()["roi"] is None

    def test_favourite_flat_baseline(self) -> None:
        ms = [hm(i, 1, 0) for i in range(3)]
        r = replay_favourite_flat(ms, S)
        assert r.n_bets == 3
        assert all(b.outcome == 0 and b.stake == D("1.00") for b in r.bets)
        ruined = replay_favourite_flat(
            [hm(i, 0, 1) for i in range(3)],
            ArbForgeSettings(bankroll=D("1.00"), max_open_fraction=1.0),
        )
        assert ruined.ruined

    def test_historical_arbs(self) -> None:
        arb = hm(0, 1, 0, soft=("2.30", "4.20", "4.00"))
        normal = hm(1, 1, 0)
        scan = historical_arbs([arb, normal], S)
        assert (scan.matches, scan.arbs, scan.alive_after_rounding) == (2, 1, 1)
        assert scan.best_margin == pytest.approx(1 / (1 / 2.3 + 1 / 4.2 + 1 / 4.0) - 1)


def metrics(ll: float) -> Metrics:
    return Metrics(n=100, log_loss=ll, brier=0.6, rps=0.2, accuracy=0.5, ece=0.02, calibration=())


def reports(model_ll: dict[int, float], const_ll: dict[int, float]) -> dict[str, ModelReport]:
    def rep(name: str, by: dict[int, float]) -> ModelReport:
        return ModelReport(
            name, metrics(sum(by.values()) / len(by)), {f: metrics(v) for f, v in by.items()}
        )

    return {
        "m": rep("m", model_ll),
        "constant": rep("constant", const_ll),
        "market": rep("market", {f: v - 0.05 for f, v in const_ll.items()}),
    }


def strategy(n: int, pnl_each: str, clv: float) -> StrategyResult:
    from soccer_quant.arbforge.backtest import BetRecord

    r = StrategyResult("m", D(100))
    bank = D(100)
    for i in range(n):
        bank += D(pnl_each)
        r.bets.append(
            BetRecord(
                f"m{i}", T0, 0, "b365", D("2"), D("1"), 0.5, 0.0, clv, None, True, D(pnl_each), bank
            )
        )
    return r


class TestGate:
    def test_all_checks_pass(self) -> None:
        g = evaluate_gate(
            "m",
            reports({1: 1.00, 2: 1.00, 3: 1.10}, {1: 1.05, 2: 1.05, 3: 1.05}),
            strategy(120, "0.10", 0.02),
            strategy(120, "0.01", -0.01),
        )
        assert g.passed
        assert all(g.checks[c] for c in REQUIRED_CHECKS)
        assert g.details["beats_market_log_loss"] is False

    @pytest.mark.parametrize(
        ("model_ll", "n", "pnl", "clv", "failing"),
        [
            ({1: 1.10, 2: 1.10}, 120, "0.10", 0.02, "beats_constant_log_loss"),
            ({1: 0.80, 2: 1.06}, 120, "0.10", 0.02, "beats_constant_majority_folds"),
            ({1: 1.00, 2: 1.00}, 50, "0.10", 0.02, "enough_bets"),
            ({1: 1.00, 2: 1.00}, 120, "0.10", -0.01, "positive_clv"),
            ({1: 1.00, 2: 1.00}, 120, "-0.10", 0.02, "beats_naive_betting_roi"),
        ],
    )
    def test_each_check_can_fail(
        self, model_ll: dict[int, float], n: int, pnl: str, clv: float, failing: str
    ) -> None:
        g = evaluate_gate(
            "m",
            reports(model_ll, dict.fromkeys(model_ll, 1.05)),
            strategy(n, pnl, clv),
            strategy(120, "0.01", -0.01),
        )
        assert not g.passed
        assert not g.checks[failing]

    def test_synthetic_never_passes_and_is_never_recorded(self) -> None:
        g = evaluate_gate(
            "m",
            reports({1: 1.0, 2: 1.0}, {1: 1.05, 2: 1.05}),
            strategy(120, "0.10", 0.02),
            strategy(120, "0.01", -0.01),
            synthetic=True,
        )
        assert not g.passed
        conn = db.connect(":memory:")
        with pytest.raises(ValueError, match="synthetic"):
            record_gate(conn, g, now=T0)

    def test_record_gate_feeds_scanner_trust(self) -> None:
        conn = db.connect(":memory:")
        g = GateResult(model=CONSENSUS_EV, passed=True, checks={}, details={"x": 1})
        record_gate(conn, g, now=T0)
        assert CONSENSUS_EV == EV_METHOD_NAME
        assert gate_passed(conn, EV_METHOD_NAME)
        row = conn.execute("SELECT report_json FROM model_gate_results").fetchone()
        assert json.loads(row["report_json"])["x"] == 1


@pytest.fixture(scope="module")
def csv_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("fd")
    # Unmarked: these CLI tests stand in for real football-data files.
    write_league(d / "E0.csv", seasons=4, teams=12, seed=5, mark=False)
    return d


class TestRunBacktest:
    def test_end_to_end(self, csv_dir: Path) -> None:
        matches = load_csvs(sorted(csv_dir.glob("*.csv"))).matches
        report = run_backtest(
            matches, S, models=["elo"], min_bets=10, synthetic=True, totals_models=["poisson"]
        )
        assert set(report.model_reports) == {"constant", "market", "elo"}
        assert set(report.strategies) == {"elo", CONSENSUS_EV}
        assert set(report.gates) == {
            "elo",
            CONSENSUS_EV,
            "totals_poisson",
            "totals_consensus_ev",
        }
        assert set(report.totals_reports) == {"constant", "market", "poisson"}
        assert report.totals_baseline is not None

        assert not any(g.passed for g in report.gates.values())  # synthetic
        assert report.baseline.name == "favourite_flat"
        assert report.arbs.matches == len(report.walk_forward.rows)
        for s in [*report.strategies.values(), *report.totals_strategies.values()]:
            for b in s.bets:  # 5% of the bankroll *before* this bet
                assert b.sized_on is not None
                assert b.stake <= Decimal("0.05") * b.sized_on


class TestCli:
    @pytest.mark.parametrize("flag", [["--min-bets", "10"], ["--min-train-seasons", "1"]])
    def test_record_refuses_weakened_gate(self, flag: list[str]) -> None:
        with pytest.raises(SystemExit):
            main(["--csv", "x.csv", "--record", *flag])

    def test_marked_synthetic_csv_refuses_record(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
        path = write_league(tmp_path / "E0.csv", seasons=3, teams=6, seed=1)
        with pytest.raises(SystemExit):
            main(["--csv", str(path), "--record"])
        assert "synthetic" in capsys.readouterr().err.lower()
        args = ["--csv", str(path), "--models", "elo", "--totals-models", "", "--ruin-sims", "0"]
        assert main(args) == 0
        assert "SYNTHETIC DATA" in capsys.readouterr().out

    def test_synthetic_refuses_record(self) -> None:
        with pytest.raises(SystemExit):
            main(["--synthetic", "--record"])

    def test_csv_run_records_gates_and_writes_json(
        self,
        csv_dir: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        dbp = tmp_path / "af.sqlite3"
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(dbp))
        out_json = tmp_path / "report.json"
        assert (
            main(
                [
                    "--csv",
                    str(csv_dir),
                    "--models",
                    "elo",
                    "--totals-models",
                    "",
                    "--record",
                    "--json",
                    str(out_json),
                ]
            )
            == 0
        )
        out = capsys.readouterr().out
        assert "GATE" in out
        assert "favourite_flat" in out
        conn = sqlite3.connect(dbp)
        names = {r[0] for r in conn.execute("SELECT model_name FROM model_gate_results")}
        assert names == {"elo", CONSENSUS_EV}
        assert set(json.loads(out_json.read_text())) == {"elo", CONSENSUS_EV}

    def test_holdout_season_withheld_and_not_recordable(
        self,
        csv_dir: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
        seasons = sorted({m.season for m in load_csvs(sorted(csv_dir.glob("*.csv"))).matches})
        last = seasons[-1]
        with pytest.raises(SystemExit):
            main(["--csv", str(csv_dir), "--holdout-season", str(last), "--record"])
        capsys.readouterr()
        base = ["--csv", str(csv_dir), "--models", "elo", "--totals-models", ""]
        args = [*base, "--no-cache", "--ruin-sims", "0"]
        assert main([*args, "--holdout-season", str(last)]) == 0
        captured = capsys.readouterr()
        assert "HOLDOUT: withheld" in captured.err
        held = captured.out.split("test folds=")[1].split(" rows=")[0]
        assert main(args) == 0
        full = capsys.readouterr().out.split("test folds=")[1].split(" rows=")[0]
        assert str(last) in full
        assert str(last) not in held

    def test_synthetic_run_prints_warning(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert main(["--synthetic", "--models", "elo"]) == 0
        out = capsys.readouterr().out
        assert "SYNTHETIC DATA" in out
        assert "never trusted" in out


class TestClvSignificance:
    def strat(self, clvs: list[float]) -> StrategyResult:
        from soccer_quant.arbforge.backtest import BetRecord

        r = StrategyResult("m", D(100))
        for i, c in enumerate(clvs):
            r.bets.append(
                BetRecord(
                    f"m{i}", T0, 0, "b365", D("2"), D("1"), 0.5, 0.0, c, None, True, D("0"), D(100)
                )
            )
        return r

    def test_bonferroni_makes_marginal_edges_fail(self) -> None:
        import random

        rng = random.Random(0)
        clvs = [rng.gauss(0.01, 0.08) for _ in range(150)]  # small edge, noisy
        one = clv_t_test(self.strat(clvs), trials=1)
        many = clv_t_test(self.strat(clvs), trials=20)
        assert one.p_value == many.p_value
        assert many.alpha == pytest.approx(0.05 / 20)
        assert one.mean is not None
        assert one.mean > 0
        assert many.p_value > many.alpha  # not significant once 20 trials are accounted for

    def test_strong_edge_passes_even_with_trials(self) -> None:
        import random

        rng = random.Random(1)
        clvs = [rng.gauss(0.03, 0.05) for _ in range(300)]
        res = clv_t_test(self.strat(clvs), trials=20)
        assert res.p_value < res.alpha

    def test_edge_cases(self) -> None:
        assert clv_t_test(self.strat([0.1, 0.2])).p_value == 1.0
        assert clv_t_test(self.strat([0.02] * 5)).p_value == 0.0
        assert clv_t_test(self.strat([-0.02] * 5)).p_value == 1.0
        with pytest.raises(ValueError, match="trials"):
            clv_t_test(self.strat([0.1]), trials=0)

    def test_gate_records_the_test(self) -> None:
        g = evaluate_gate(
            "m",
            reports({1: 1.0, 2: 1.0}, {1: 1.05, 2: 1.05}),
            strategy(120, "0.10", 0.02),
            strategy(120, "0.01", -0.01),
            trials=7,
        )
        assert g.checks["clv_significant"]
        assert g.details["clv_t_test"]["trials"] == 7


class TestSlippageAndRuin:
    def test_roi_with_slippage(self) -> None:
        ms = [hm(i, 2 if i % 2 else 0, 1) for i in range(20)]
        r = replay_strategy("x", ms, lambda _: (0.50, 0.25, 0.25), S)
        base = r.roi_with_slippage(0.0)
        assert base == pytest.approx(r.roi)
        worse = r.roi_with_slippage(0.05)
        assert worse is not None
        assert base is not None
        assert worse < base
        assert StrategyResult("e", D(100)).roi_with_slippage(0.02) is None
        with pytest.raises(ValueError, match="slippage"):
            r.roi_with_slippage(1.0)

    def test_ruin_analysis_market_vs_model(self) -> None:
        from soccer_quant.arbforge.backtest.replay import BetRecord
        from soccer_quant.arbforge.backtest.ruin import ruin_analysis

        # Model thinks 60% at 2.0 (EV +20%); the close says 45% (clv = 0.45*2-1 = -0.10).
        bets = [
            BetRecord(
                f"m{i}", T0, 0, "b365", D("2.0"), D("5"), 0.60, 0.2, -0.10, None, True, D(0), D(100)
            )
            for i in range(300)
        ]
        ra = ruin_analysis(bets, S, simulations=200, seed=1)
        assert ra is not None
        assert ra.market_true_median is not None
        assert ra.model_true_median > S.bankroll > ra.market_true_median
        assert ra.market_true_p_halved is not None
        assert ra.market_true_p_halved > ra.model_true_p_halved
        assert ruin_analysis([], S) is None

    def test_ruin_without_clv_has_no_market_view(self) -> None:
        from soccer_quant.arbforge.backtest.replay import BetRecord
        from soccer_quant.arbforge.backtest.ruin import ruin_analysis

        bets = [
            BetRecord(
                "m", T0, 0, "b365", D("2.0"), D("1"), 0.55, 0.1, None, None, True, D(0), D(100)
            )
        ]
        ra = ruin_analysis(bets, S, simulations=10)
        assert ra is not None
        assert ra.market_true_ruin is None


def test_book_softness() -> None:
    from soccer_quant.arbforge.backtest import book_softness

    # b365 posts Home 2.50 vs a ~2.27 fair close: +EV on Home; bw is tight.
    m = hm(0, 1, 0)
    m2 = dataclasses.replace(m, pre_1x2={**m.pre_1x2, "bw": (D("2.10"), D("3.20"), D("3.10"))})
    ranking = book_softness([m2])
    assert [b.book for b in ranking] == ["b365", "bw"]
    assert ranking[0].positive_share > ranking[1].positive_share
    assert all(b.prices == 3 for b in ranking)
    assert book_softness([dataclasses.replace(m, close_1x2={})]) == []


def test_simultaneous_kickoffs_are_sized_together() -> None:
    """Review #5: 40 matches at the same kickoff are sized on the same starting
    bankroll, total open stake never exceeds it, and none is sized on another's result."""
    ms = [dataclasses.replace(hm(0, 0, 1), home=f"H{i}", away=f"A{i}") for i in range(40)]
    r = replay_strategy("x", ms, lambda _: (0.50, 0.25, 0.25), S)
    assert r.n_bets > 0
    assert {b.sized_on for b in r.bets} == {S.bankroll}
    cap = D(str(S.max_open_fraction)) * S.bankroll
    assert sum(b.stake for b in r.bets) <= cap
    assert all(b.stake == r.bets[0].stake for b in r.bets[:5])  # not resized after losses
    flat = replay_favourite_flat(ms, S)
    assert sum(b.stake for b in flat.bets) <= cap


def test_concurrency_windows() -> None:
    from soccer_quant.arbforge.backtest.replay import concurrency_windows

    times = [T0, T0 + timedelta(minutes=30), T0 + timedelta(hours=3), T0 + timedelta(hours=4)]
    groups = concurrency_windows(times, lambda t: t)
    assert [len(g) for g in groups] == [2, 2]
    assert concurrency_windows([], lambda t: t) == []


class TestSegments:
    def test_per_league_breakdown_shows_losers_and_small_samples(self) -> None:
        from soccer_quant.arbforge.backtest.__main__ import _league_lines

        win = hm(0, 2, 0)
        lose = dataclasses.replace(hm(1, 0, 2), league="SP1")
        r = replay_strategy("x", [win, lose], lambda _: (0.50, 0.25, 0.25), S)
        segs = {s.key: s for s in r.segments()}
        assert set(segs) == {"E0", "SP1"}
        e0_roi = segs["E0"].roi
        assert e0_roi is not None
        assert e0_roi > 0
        assert segs["SP1"].roi == pytest.approx(-1.0)
        assert segs["SP1"].small_sample
        assert sum(s.n_bets for s in segs.values()) == r.n_bets
        assert sum((s.pnl for s in segs.values()), D(0)) == r.pnl
        out = "\n".join(_league_lines([r]))
        assert "SP1* n=1 roi=-100.00%" in out

    def test_single_league_renders_nothing(self) -> None:
        from soccer_quant.arbforge.backtest.__main__ import _league_lines

        r = replay_strategy("x", [hm(0, 2, 0)], lambda _: (0.50, 0.25, 0.25), S)
        assert _league_lines([r]) == []


class TestLineShopping:
    def test_gain_over_median_soft_book(self) -> None:
        from soccer_quant.arbforge.backtest.replay import line_shopping_value

        m = dataclasses.replace(
            hm(0, 2, 0),
            pre_1x2={
                "b365": (D("2.50"), D("3.40"), D("3.00")),
                "bw": (D("2.30"), D("3.40"), D("3.00")),
                "wh": (D("2.00"), D("3.40"), D("3.00")),
                "ps": (D("2.30"), D("3.40"), D("3.30")),
            },
        )
        r = replay_strategy("x", [m], lambda _: (0.50, 0.25, 0.25), S)
        (bet,) = r.bets
        assert bet.price == D("2.50")
        # Median soft home price is 2.30 (Pinnacle excluded).
        assert line_shopping_value(r.bets, [m]) == pytest.approx(2.50 / 2.30 - 1)

    def test_single_soft_book_has_no_shopping_value(self) -> None:
        from soccer_quant.arbforge.backtest.replay import line_shopping_value

        m = hm(0, 2, 0)
        r = replay_strategy("x", [m], lambda _: (0.50, 0.25, 0.25), S)
        assert line_shopping_value(r.bets, [m]) is None


class TestSeasonSegments:
    def test_per_season_lines_count_losing_folds(self, csv_dir: Path) -> None:
        from soccer_quant.arbforge.backtest.__main__ import _season_lines

        matches = load_csvs(sorted(csv_dir.glob("*.csv"))).matches
        report = run_backtest(
            matches, S, models=["elo"], min_bets=10, synthetic=True, totals_models=[]
        )
        lines = _season_lines(report)
        assert lines[1].startswith("Per-season")
        elo = next(line for line in lines if line.strip().startswith("elo "))
        seasons = {str(r.match.season) for r in report.walk_forward.rows}
        assert any(f"{s} n=" in elo or f"{s}* n=" in elo for s in seasons)
        assert "losing " in elo


class TestReplayCircuitBreaker:
    def test_losing_strategy_halts_then_resumes(self) -> None:
        # Always backs the away side at 3.0 and always loses: draws down fast.
        ms = [hm(i, 2, 0) for i in range(120)]
        r = replay_strategy("loser", ms, lambda _: (0.20, 0.25, 0.55), S)
        assert r.halted_flags > 0
        staked_days = [b.kickoff for b in r.bets]
        # Bets stop during the halt and resume after the 14-day cooldown.
        from itertools import pairwise

        gaps = [b - a for a, b in pairwise(staked_days)]
        assert max(gaps) >= timedelta(days=S.drawdown_halt_days)
        # It still loses after each cooldown (by design), but no halted day bets.
        assert r.flagged_zero_stake >= r.halted_flags

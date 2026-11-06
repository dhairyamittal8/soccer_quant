from __future__ import annotations

import dataclasses
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from soccer_quant.arbforge.models import (
    FEATURE_NAMES,
    EloConfig,
    EvalRow,
    HistoricalMatch,
    LoadReport,
    WalkForwardResult,
    calibration_bins,
    compute_metrics,
    default_predictors,
    evaluate,
    load_csvs,
    market_probs,
    parse_rows,
    pre_match_elo_diffs,
    pre_match_features,
    run_walk_forward,
)
from soccer_quant.arbforge.models.synthetic import write_league
from soccer_quant.arbforge.models.walkforward import (
    ConstantBaseline,
    season_folds,
    weekly_blocks,
)

D = Decimal


def match(
    day: int,
    home: str = "A",
    away: str = "B",
    hg: int = 1,
    ag: int = 0,
    season: int = 2023,
    **kw: object,
) -> HistoricalMatch:
    return HistoricalMatch(
        league="E0",
        season=season,
        kickoff=datetime(2023, 8, 1, 14, tzinfo=UTC) + timedelta(days=day),
        home=home,
        away=away,
        home_goals=hg,
        away_goals=ag,
        **kw,  # type: ignore[arg-type]
    )


@pytest.fixture(scope="module")
def synthetic_matches(tmp_path_factory: pytest.TempPathFactory) -> list[HistoricalMatch]:
    d = tmp_path_factory.mktemp("synth")
    path = write_league(d / "E0.csv", seasons=4, teams=12, seed=3)
    return load_csvs([path]).matches


class TestHistory:
    def row(self, **over: str) -> dict[str, str]:
        base = {
            "Div": "E0",
            "Date": "12/08/2023",
            "Time": "15:00",
            "HomeTeam": "Arsenal",
            "AwayTeam": "Forest",
            "FTHG": "2",
            "FTAG": "1",
            "PSH": "1.30",
            "PSD": "5.50",
            "PSA": "10.0",
            "PSCH": "1.28",
            "PSCD": "5.75",
            "PSCA": "11.0",
            "B365H": "1.29",
            "B365D": "5.50",
            "B365A": "",
            "P>2.5": "1.60",
            "P<2.5": "2.40",
        }
        base.update(over)
        return base

    def test_parse_row(self) -> None:
        report = LoadReport()
        parse_rows([self.row()], report)
        (m,) = report.matches
        # 15:00 BST == 14:00 UTC
        assert m.kickoff == datetime(2023, 8, 12, 14, tzinfo=UTC)
        assert m.season == 2023
        assert m.pre_1x2["ps"] == (D("1.30"), D("5.50"), D("10.0"))
        assert m.close_1x2["ps"] == (D("1.28"), D("5.75"), D("11.0"))
        assert "b365" not in m.pre_1x2  # missing away price drops the whole triple
        assert m.pre_ou25["ps"] == (D("1.60"), D("2.40"))
        assert m.outcome_index == 0

    @pytest.mark.parametrize(
        "bad",
        [{"Date": "not-a-date"}, {"FTHG": ""}, {"AwayTeam": "Arsenal"}, {"FTAG": "-1"}],
    )
    def test_bad_rows_are_skipped_and_counted(self, bad: dict[str, str]) -> None:
        report = LoadReport()
        parse_rows([self.row(**bad)], report)
        assert report.matches == []
        assert report.skipped_rows == 1

    def test_two_digit_year_no_time_and_spring_season(self) -> None:
        report = LoadReport()
        parse_rows([self.row(Date="05/03/24", Time="")], report)
        (m,) = report.matches
        assert m.kickoff == datetime(2024, 3, 5, 15, tzinfo=UTC)  # GMT in March
        assert m.season == 2023
        assert m.outcome_index == 0

    def test_load_csvs_sorts_dedups_and_handles_bom(self, tmp_path: Path) -> None:
        header = "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG\n"
        a = tmp_path / "a.csv"
        a.write_text("﻿" + header + "E0,19/08/2023,15:00,C,D,0,0\nE0,12/08/2023,15:00,A,B,1,1\n")
        b = tmp_path / "b.csv"
        b.write_text(header + "E0,12/08/2023,15:00,A,B,1,1\n")
        report = load_csvs([a, b])
        assert report.files == 2
        assert [(m.home, m.outcome_index) for m in report.matches] == [("A", 1), ("C", 1)]

    def test_market_probs(self) -> None:
        report = LoadReport()
        parse_rows([self.row()], report)
        m = report.matches[0]
        pre, close = market_probs(m), market_probs(m, closing=True)
        assert pre is not None
        assert close is not None
        assert sum(pre) == pytest.approx(1.0)
        assert market_probs(m, book="wh") is None


class TestAsOf:
    def test_elo_first_match_is_home_advantage_only(self) -> None:
        diffs = pre_match_elo_diffs([match(0), match(7, "B", "A")])
        assert diffs[0] == pytest.approx(65.0)
        assert diffs[1] < 65.0  # B lost the first game

    def test_elo_requires_chronological_order(self) -> None:
        with pytest.raises(ValueError, match="chronological"):
            pre_match_elo_diffs([match(7), match(0)])

    def test_elo_season_carryover_regresses_to_mean(self) -> None:
        ms = [match(0, hg=5, ag=0), match(400, "A", "B", season=2024)]
        no_regress = pre_match_elo_diffs(ms, dataclasses.replace(_elo_config(), carryover=1.0))
        regress = pre_match_elo_diffs(ms, dataclasses.replace(_elo_config(), carryover=0.0))
        assert regress[1] == pytest.approx(65.0)
        assert no_regress[1] > regress[1]

    def test_features_never_see_the_current_or_future_results(
        self, synthetic_matches: list[HistoricalMatch]
    ) -> None:
        ms = synthetic_matches[:300]
        base = pre_match_features(ms)
        cut = 150
        flipped = [
            *ms[:cut],
            *(
                dataclasses.replace(m, home_goals=m.away_goals, away_goals=m.home_goals + 3)
                for m in ms[cut:]
            ),
        ]
        changed = pre_match_features(flipped)
        for m in ms[: cut + 1]:  # the cut match's own features use only earlier results
            assert _same(base[m.match_id], changed[m.match_id])
        first = base[ms[0].match_id]
        assert set(first) == set(FEATURE_NAMES)
        assert math.isnan(first["home_ppg5"])
        assert math.isnan(first["home_rest_days"])


def _elo_config() -> EloConfig:
    return EloConfig()


def _same(a: dict[str, float], b: dict[str, float]) -> bool:
    return all((math.isnan(a[k]) and math.isnan(b[k])) or a[k] == pytest.approx(b[k]) for k in a)


class TestWalkForward:
    def test_folds_and_blocks(self, synthetic_matches: list[HistoricalMatch]) -> None:
        assert season_folds(synthetic_matches, 2) == [2021, 2022]
        with pytest.raises(ValueError, match="need more than"):
            season_folds(synthetic_matches, 4)
        test = [m for m in synthetic_matches if m.season == 2022]
        blocks = weekly_blocks(test)
        assert sum(len(b) for b in blocks) == len(test)
        for b in blocks:
            assert b[-1].kickoff - b[0].kickoff < timedelta(days=7)
        assert weekly_blocks([]) == []

    @pytest.mark.parametrize(
        "model", ["constant", "market", "elo", "poisson", "dixon_coles", "lightgbm"]
    )
    def test_no_leakage_from_future_results(
        self, synthetic_matches: list[HistoricalMatch], model: str
    ) -> None:
        """Rewriting every result after a cutoff must not change any prediction
        made before that cutoff."""
        ms = synthetic_matches
        test_2022 = [m for m in ms if m.season == 2022]
        cutoff = test_2022[len(test_2022) // 2].kickoff
        tampered = [
            (
                m
                if m.kickoff < cutoff
                else dataclasses.replace(m, home_goals=m.away_goals + 2, away_goals=0)
            )
            for m in ms
        ]
        a = run_walk_forward(ms, default_predictors(ms, [model]))
        b = run_walk_forward(tampered, default_predictors(tampered, [model]))
        before_a = {r.match.match_id: r.probs[model] for r in a.rows if r.match.kickoff < cutoff}
        before_b = {r.match.match_id: r.probs[model] for r in b.rows if r.match.kickoff < cutoff}
        assert before_a, "expected predictions before the cutoff"
        assert before_a.keys() == before_b.keys()
        for key, probs in before_a.items():
            assert probs == pytest.approx(before_b[key])
        for probs in before_a.values():
            assert sum(probs) == pytest.approx(1.0, abs=1e-6)

    def test_rows_are_common_across_models(self, synthetic_matches: list[HistoricalMatch]) -> None:
        names = ["constant", "market", "elo"]
        result = run_walk_forward(synthetic_matches, default_predictors(synthetic_matches, names))
        assert all(set(r.probs) == set(names) for r in result.rows)
        assert result.model_names == tuple(names)

    def test_missing_market_prices_are_excluded_and_counted(
        self, synthetic_matches: list[HistoricalMatch]
    ) -> None:
        stripped = [
            dataclasses.replace(m, pre_1x2={}) if i % 10 == 0 else m
            for i, m in enumerate(synthetic_matches)
        ]
        result = run_walk_forward(stripped, default_predictors(stripped, ["market"]))
        assert result.excluded_rows > 0

    def test_unknown_model(self, synthetic_matches: list[HistoricalMatch]) -> None:
        with pytest.raises(ValueError, match="unknown models"):
            default_predictors(synthetic_matches, ["xgboost"])

    def test_on_block_callback(self, synthetic_matches: list[HistoricalMatch]) -> None:
        calls: list[tuple[int, int]] = []
        run_walk_forward(
            synthetic_matches, [ConstantBaseline()], on_block=lambda s, i: calls.append((s, i))
        )
        assert calls[0] == (2021, 0)

    def test_constant_with_no_history(self) -> None:
        assert ConstantBaseline().predict([], [match(0)]) == [None]


class TestReport:
    def rows(self) -> list[EvalRow]:
        return [
            EvalRow(match(0, hg=1, ag=0), 2023, {"m": (0.5, 0.3, 0.2)}),
            EvalRow(match(1, hg=0, ag=0), 2023, {"m": (0.5, 0.3, 0.2)}),
        ]

    def test_hand_computed_metrics(self) -> None:
        m = compute_metrics(self.rows(), "m")
        assert m.n == 2
        assert m.log_loss == pytest.approx(-(math.log(0.5) + math.log(0.3)) / 2)
        brier_home = (0.5 - 1) ** 2 + 0.3**2 + 0.2**2
        brier_draw = 0.5**2 + (0.3 - 1) ** 2 + 0.2**2
        assert m.brier == pytest.approx((brier_home + brier_draw) / 2)
        assert m.accuracy == 0.5
        assert sum(b.n for b in m.calibration) == 6

    def test_calibration_bins_and_ece(self) -> None:
        table, ece = calibration_bins([(0.15, 0.0), (0.15, 1.0), (1.0, 1.0)])
        assert [(b.n, b.observed_rate) for b in table] == [(2, 0.5), (1, 1.0)]
        assert ece == pytest.approx(2 / 3 * 0.35)

    def test_empty_rows_raise(self) -> None:
        with pytest.raises(ValueError, match="no rows"):
            compute_metrics([], "m")

    def test_evaluate_by_fold(self) -> None:
        wf = WalkForwardResult(rows=self.rows(), folds=[2023, 2024], model_names=("m",))
        report = evaluate(wf)["m"]
        assert set(report.by_fold) == {2023}
        assert report.pooled.n == 2


class TestTunedElo:
    def test_selection_uses_only_history_and_is_recorded(
        self, synthetic_matches: list[HistoricalMatch]
    ) -> None:
        from soccer_quant.arbforge.models.tuned_elo import GRID, TunedEloModel

        ordered = sorted(synthetic_matches, key=lambda m: (m.kickoff, m.match_id))
        model = TunedEloModel(ordered)
        res = run_walk_forward(ordered, [model])
        assert res.rows
        assert set(model.chosen) == {2021, 2022}
        assert all(c in GRID for c in model.chosen.values())
        # Not enough seasons for an inner fold: no prediction.
        assert TunedEloModel(ordered).predict(
            [m for m in ordered if m.season == 2019], [m for m in ordered if m.season == 2020][:2]
        ) == [None, None]

    def test_no_leakage(self, synthetic_matches: list[HistoricalMatch]) -> None:
        cutoff = [m for m in synthetic_matches if m.season == 2022][60].kickoff
        tampered = [
            m if m.kickoff < cutoff else dataclasses.replace(m, home_goals=0, away_goals=5)
            for m in synthetic_matches
        ]

        def run(ms: list[HistoricalMatch]) -> dict[str, tuple[float, float, float]]:
            res = run_walk_forward(ms, default_predictors(ms, ["elo_tuned"]))
            return {
                r.match.match_id: r.probs["elo_tuned"] for r in res.rows if r.match.kickoff < cutoff
            }

        a, b = run(synthetic_matches), run(tampered)
        assert a
        for key, probs in a.items():
            assert probs == pytest.approx(b[key])

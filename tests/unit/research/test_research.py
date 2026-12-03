"""Tests for soccer_quant.research: each vectorized helper is pinned to the
platform's own scalar reference implementation, and every walk-forward
stage is checked for the one property the whole study rests on -- a
prediction for a match never depends on that match or anything after it."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities
from soccer_quant.models.metrics import ranked_probability_score as scalar_rps
from soccer_quant.models.scoreline_matrix import build as build_scoreline_matrix
from soccer_quant.pricing.overround import shin_overround_removal
from soccer_quant.research import betting, evaluation, football_data, walkforward

# ---------------------------------------------------------------------------
# Synthetic league
# ---------------------------------------------------------------------------

TEAMS = ("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot")
STRENGTH = {
    "Alpha": 0.5,
    "Bravo": 0.3,
    "Charlie": 0.1,
    "Delta": -0.1,
    "Echo": -0.3,
    "Foxtrot": -0.5,
}


def _synthetic_matches(seasons: int = 3, seed: int = 0) -> pd.DataFrame:
    """A six-team double round robin per season, repeated four times, with
    goals drawn from a known strength model and plausible odds attached."""
    rng = np.random.default_rng(seed)
    rows = []
    for season in range(2012, 2012 + seasons):
        day = date(season, 8, 1)
        for _ in range(4):
            for home in TEAMS:
                for away in TEAMS:
                    if home == away:
                        continue
                    lam = np.exp(0.25 + STRENGTH[home] - STRENGTH[away] / 2)
                    mu = np.exp(STRENGTH[away] - STRENGTH[home] / 2)
                    rows.append(
                        {
                            "league": "E0",
                            "tier": 1,
                            "season": season,
                            "date": pd.Timestamp(day),
                            "home": home,
                            "away": away,
                            "hg": int(rng.poisson(lam)),
                            "ag": int(rng.poisson(mu)),
                            "hs": 12.0,
                            "as_": 10.0,
                            "hst": 4.0,
                            "ast": 3.0,
                        }
                    )
                    day += timedelta(days=1)
    frame = pd.DataFrame(rows)
    frame["result"] = np.select(
        [frame["hg"] > frame["ag"], frame["hg"] == frame["ag"]], ["H", "D"], "A"
    )
    return frame


# ---------------------------------------------------------------------------
# football_data
# ---------------------------------------------------------------------------


class TestFootballData:
    def test_season_codes(self) -> None:
        assert football_data.season_code(2019) == "1920"
        assert football_data.season_code(1999) == "9900"
        assert football_data.season_label(2024) == "2024-25"

    def test_shin_rows_match_the_platform_implementation(self) -> None:
        prices = np.array([[2.10, 3.40, 3.60], [1.45, 4.50, 7.50]])
        fair = football_data.shin_probabilities(prices)
        for row, expected in zip(prices, fair, strict=True):
            reference = shin_overround_removal([Decimal(repr(float(p))) for p in row]).probabilities
            np.testing.assert_allclose(expected, reference)
        np.testing.assert_allclose(fair.sum(axis=1), 1.0)

    def test_incomplete_books_stay_nan(self) -> None:
        fair = football_data.shin_probabilities(np.array([[2.0, np.nan, 3.0]]))
        assert np.isnan(fair).all()

    def test_normalize_season_picks_best_pre_closing_price(self) -> None:
        raw = pd.DataFrame(
            {
                "Date": ["10/08/2019", "11/08/19"],
                "HomeTeam": ["Alpha", "Charlie"],
                "AwayTeam": ["Bravo", "Delta"],
                "FTHG": [2, 0],
                "FTAG": [1, 0],
                "B365H": [2.0, 1.9],
                "PSH": [2.1, 1.95],
                "PSCH": [2.05, 1.9],
            }
        )
        out = football_data.normalize_season(raw, "E0", 2019)
        assert list(out["best_open_H"]) == [2.1, 1.95]
        assert list(out["best_open_book_H"]) == ["PS", "PS"]
        assert list(out["ps_close_H"]) == [2.05, 1.9]
        assert out["date"].iloc[1] == pd.Timestamp("2019-08-11")


# ---------------------------------------------------------------------------
# walkforward
# ---------------------------------------------------------------------------


class TestOutcomeProbabilities:
    @pytest.mark.parametrize(("lam", "mu", "rho"), [(1.4, 1.1, -0.08), (2.6, 0.5, -0.02)])
    def test_matches_scoreline_matrix_build(self, lam: float, mu: float, rho: float) -> None:
        matrix = build_scoreline_matrix(lam, mu, rho=rho)
        got = walkforward.outcome_probabilities(np.array([lam]), np.array([mu]), rho)[0]
        assert got[0] == pytest.approx(matrix.home_win_probability)
        assert got[1] == pytest.approx(matrix.draw_probability)
        assert got[2] == pytest.approx(matrix.away_win_probability)
        assert got[3] == pytest.approx(matrix.over_probability())


class TestElo:
    def test_strong_teams_end_rated_higher(self) -> None:
        matches = _synthetic_matches()
        elo = walkforward.compute_elo(matches)
        final = matches.assign(r=elo["elo_home"]).groupby("home")["r"].last()
        assert final["Alpha"] > final["Foxtrot"]

    def test_ratings_are_pre_match(self) -> None:
        matches = _synthetic_matches(seasons=1)
        elo = walkforward.compute_elo(matches)
        assert (elo.loc[0, ["elo_home", "elo_away"]] == 1500.0).all()
        altered = matches.copy()
        altered.loc[10, ["hg", "ag"]] = [9, 0]
        elo_altered = walkforward.compute_elo(altered)
        pd.testing.assert_frame_equal(elo.iloc[:11], elo_altered.iloc[:11])

    def test_probabilities_are_nan_in_the_burn_in_season(self) -> None:
        matches = _synthetic_matches()
        probs = walkforward.elo_probabilities(matches, walkforward.compute_elo(matches))
        assert probs[matches["season"] == 2012].isna().all().all()
        later = probs[matches["season"] > 2012].to_numpy()
        np.testing.assert_allclose(later.sum(axis=1), 1.0)


class TestDixonColesWalkForward:
    def test_no_lookahead(self) -> None:
        matches = _synthetic_matches()
        preds = walkforward.dixon_coles_predictions(matches, xi=0.002)
        # Rewriting the scores of the final week must not move any earlier prediction.
        cutoff = matches["date"].max() - pd.Timedelta(days=6)
        altered = matches.copy()
        late = altered["date"] >= cutoff
        altered.loc[late, "hg"] = 9
        preds_altered = walkforward.dixon_coles_predictions(altered, xi=0.002)
        pd.testing.assert_frame_equal(preds[~late], preds_altered[~late])

    def test_predictions_sum_to_one_and_favour_the_stronger_side(self) -> None:
        matches = _synthetic_matches()
        preds = walkforward.dixon_coles_predictions(matches, xi=0.002).dropna()
        np.testing.assert_allclose(preds[["dc_H", "dc_D", "dc_A"]].sum(axis=1), 1.0)
        joined = matches.loc[preds.index]
        alpha_home = preds[(joined["home"] == "Alpha") & (joined["away"] == "Foxtrot")]
        assert (alpha_home["dc_H"] > 0.6).all()


class TestForm:
    def test_first_appearance_has_no_form_and_values_are_pre_match(self) -> None:
        matches = _synthetic_matches(seasons=1)
        form = walkforward.compute_form(matches)
        assert np.isnan(form["h_gf"].to_numpy()[0])
        first_alpha = matches.index[(matches["home"] == "Alpha")][1]
        prior = matches.loc[: first_alpha - 1]
        last_alpha = prior[(prior["home"] == "Alpha") | (prior["away"] == "Alpha")].index.max()
        assert not np.isnan(form.loc[first_alpha, "h_gf"])
        assert last_alpha < first_alpha


# ---------------------------------------------------------------------------
# evaluation
# ---------------------------------------------------------------------------


class TestEvaluation:
    probs = np.array([[0.5, 0.3, 0.2], [0.2, 0.3, 0.5], [0.6, 0.25, 0.15]])
    actual = np.array([0, 2, 1])

    def test_rps_matches_the_platform_scalar(self) -> None:
        got = evaluation.ranked_probability_score(self.probs, self.actual)
        for p, a, g in zip(self.probs, self.actual, got, strict=True):
            mw = MatchWinnerProbabilities(home=p[0], draw=p[1], away=p[2])
            selection = (
                MatchWinnerSelection.HOME,
                MatchWinnerSelection.DRAW,
                MatchWinnerSelection.AWAY,
            )[a]
            ordered = mw.ordered_for_rps()
            actual_index = {
                MatchWinnerSelection.AWAY: 0,
                MatchWinnerSelection.DRAW: 1,
                MatchWinnerSelection.HOME: 2,
            }[selection]
            assert g == pytest.approx(scalar_rps(ordered, actual_index))

    def test_log_loss_and_brier(self) -> None:
        assert evaluation.log_loss(self.probs, self.actual)[0] == pytest.approx(-np.log(0.5))
        assert evaluation.brier(self.probs, self.actual)[0] == pytest.approx(0.25 + 0.09 + 0.04)

    def test_paired_bootstrap_brackets_the_mean(self) -> None:
        rng = np.random.default_rng(1)
        a, b = rng.normal(1.0, 0.1, 500), rng.normal(0.9, 0.1, 500)
        mean, low, high = evaluation.paired_bootstrap(a, b, np.arange(500) // 5)
        assert low < mean < high
        assert low > 0

    def test_perfectly_calibrated_forecasts_have_small_ece(self) -> None:
        rng = np.random.default_rng(2)
        probs = rng.dirichlet([3, 2, 2], size=20000)
        actual = np.array([rng.choice(3, p=p) for p in probs])
        assert evaluation.expected_calibration_error(probs, actual) < 0.01


# ---------------------------------------------------------------------------
# betting
# ---------------------------------------------------------------------------


def _book(n: int = 4) -> pd.DataFrame:
    frame = pd.DataFrame(
        {
            "date": pd.to_datetime(["2020-01-01", "2020-01-01", "2020-01-02", "2020-01-03"][:n]),
            "league": "E0",
            "season": 2019,
            "result": ["H", "A", "D", "H"][:n],
            "m_H": [0.60, 0.30, 0.30, 0.45],
            "m_D": [0.25, 0.30, 0.40, 0.30],
            "m_A": [0.15, 0.40, 0.30, 0.25],
            "best_open_H": [2.0, 3.0, 3.0, 2.0],
            "best_open_D": [3.5, 3.4, 3.0, 3.3],
            "best_open_A": [6.0, 2.2, 2.6, 4.0],
            "p_close_H": [0.52, 0.31, 0.33, 0.47],
            "p_close_D": [0.27, 0.30, 0.34, 0.28],
            "p_close_A": [0.21, 0.39, 0.33, 0.25],
        }
    )
    for o in ("H", "D", "A"):
        frame[f"ps_open_{o}"] = frame[f"best_open_{o}"]
        frame[f"best_open_book_{o}"] = "B365"
    return frame


class TestBetting:
    cols = ("m_H", "m_D", "m_A")

    def test_select_bets_takes_the_highest_ev_selection_above_threshold(self) -> None:
        bets = betting.select_bets(_book(), self.cols, betting.Strategy(0.05, 10.0))
        # Row 0: home EV 0.20. Row 1: max EV is away 0.4*2.2-1=-0.12 -> no bet.
        # Row 2: draw EV 0.20. Row 3: away EV 0.0 -> no bet.
        assert list(bets["selection"]) == ["H", "D"]
        assert list(bets["profit"]) == [1.0, 2.0]
        assert bets["clv"].iloc[0] == pytest.approx(2.0 * 0.52 - 1)

    def test_max_odds_filters_long_prices(self) -> None:
        bets = betting.select_bets(_book(), self.cols, betting.Strategy(0.05, 2.5))
        assert list(bets["selection"]) == ["H"]

    def test_palpable_error_filter_skips_prices_far_above_pinnacle(self) -> None:
        book = _book()
        book.loc[0, "ps_open_H"] = 2.0 / (betting.MAX_PRICE_RATIO + 0.05)
        bets = betting.select_bets(book, self.cols, betting.Strategy(0.05, 10.0))
        assert list(bets["selection"]) == ["D"]

    def test_summary_and_kelly_path(self) -> None:
        bets = betting.select_bets(_book(), self.cols, betting.Strategy(0.05, 10.0))
        summary = betting.summarize(bets, n_resamples=200)
        assert summary.n_bets == 2
        assert summary.roi == pytest.approx(1.5)
        assert summary.clv_low <= summary.mean_clv <= summary.clv_high
        path = betting.kelly_path(bets, start=Decimal("1000"))
        assert len(path) == 2
        assert path["bankroll"].iloc[-1] > 1000

    def test_strategy_selection_respects_min_bets(self) -> None:
        grid = [betting.Strategy(0.05, 10.0), betting.Strategy(0.5, 10.0)]
        strategy, table = betting.select_strategy(_book(), self.cols, grid, min_bets=1)
        assert strategy == betting.Strategy(0.05, 10.0)
        assert len(table) == 2

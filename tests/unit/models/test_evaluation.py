"""Tests for soccer_quant.models.evaluation."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import (
    MatchWinnerRunner,
    MatchWinnerSelection,
    OverUnderRunner,
    OverUnderSelection,
)
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.models.evaluation import (
    bookmaker_implied_probabilities,
    evaluate_match_winner_source,
    match_winner_predictions,
)
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities
from soccer_quant.models.metrics import ranked_probability_score

KICKOFF = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)
PREDICTION_TIME = KICKOFF - timedelta(hours=2)


class TestMatchWinnerPredictions:
    def test_builds_one_prediction_per_selection_with_the_matching_probability(
        self, fixture_id: Callable[[str], CanonicalId]
    ) -> None:
        fid = fixture_id("Arsenal-Chelsea")
        probs = MatchWinnerProbabilities(home=0.5, draw=0.3, away=0.2)

        predictions = match_winner_predictions(
            fid,
            probs,
            model_version="poisson_v1",
            feature_set="poisson",
            feature_set_version="v1",
            prediction_timestamp=PREDICTION_TIME,
        )

        assert len(predictions) == 3
        by_selection = {
            p.runner.selection: p for p in predictions if isinstance(p.runner, MatchWinnerRunner)
        }
        assert by_selection[MatchWinnerSelection.HOME].predicted_probability == 0.5
        assert by_selection[MatchWinnerSelection.DRAW].predicted_probability == 0.3
        assert by_selection[MatchWinnerSelection.AWAY].predicted_probability == 0.2
        assert all(p.fixture_id == fid for p in predictions)
        assert all(p.model_version == "poisson_v1" for p in predictions)

    def test_a_zero_probability_is_floored_rather_than_rejected(
        self, fixture_id: Callable[[str], CanonicalId]
    ) -> None:
        # A valid MatchWinnerProbabilities can still carry an exact 0.0 (a
        # source saturated to full confidence on the other two outcomes);
        # Prediction.predicted_probability requires > 0.
        fid = fixture_id("Arsenal-Chelsea")
        probs = MatchWinnerProbabilities(home=1.0, draw=0.0, away=0.0)

        predictions = match_winner_predictions(
            fid,
            probs,
            model_version="poisson_v1",
            feature_set="poisson",
            feature_set_version="v1",
            prediction_timestamp=PREDICTION_TIME,
        )

        by_selection = {
            p.runner.selection: p for p in predictions if isinstance(p.runner, MatchWinnerRunner)
        }
        assert by_selection[MatchWinnerSelection.DRAW].predicted_probability > 0.0
        assert by_selection[MatchWinnerSelection.AWAY].predicted_probability > 0.0


class TestBookmakerImpliedProbabilities:
    def test_normalizes_away_the_overround(
        self,
        fixture_id: Callable[[str], CanonicalId],
        odds: RecordRepository[OddsQuote],
        make_odds_quote: Callable[..., OddsQuote],
    ) -> None:
        fid = fixture_id("Arsenal-Chelsea")
        odds.add_all(
            [
                make_odds_quote(
                    fid,
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.0",
                    KICKOFF - timedelta(hours=3),
                ),
                make_odds_quote(
                    fid,
                    MatchWinnerRunner(selection=MatchWinnerSelection.DRAW),
                    "3.0",
                    KICKOFF - timedelta(hours=3),
                ),
                make_odds_quote(
                    fid,
                    MatchWinnerRunner(selection=MatchWinnerSelection.AWAY),
                    "4.0",
                    KICKOFF - timedelta(hours=3),
                ),
            ]
        )
        # Raw implied: 0.5 + 0.3333 + 0.25 = 1.0833 (overround present).

        probs = bookmaker_implied_probabilities(fid, odds, as_of=PREDICTION_TIME)

        assert probs is not None
        assert probs.home + probs.draw + probs.away == pytest.approx(1.0)
        raw_total = 1 / 2.0 + 1 / 3.0 + 1 / 4.0
        assert probs.home == pytest.approx((1 / 2.0) / raw_total)
        assert probs.draw == pytest.approx((1 / 3.0) / raw_total)
        assert probs.away == pytest.approx((1 / 4.0) / raw_total)

    def test_an_incomplete_book_returns_none(
        self,
        fixture_id: Callable[[str], CanonicalId],
        odds: RecordRepository[OddsQuote],
        make_odds_quote: Callable[..., OddsQuote],
    ) -> None:
        fid = fixture_id("Arsenal-Chelsea")
        odds.add_all(
            [
                make_odds_quote(
                    fid,
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.0",
                    KICKOFF - timedelta(hours=3),
                ),
                make_odds_quote(
                    fid,
                    MatchWinnerRunner(selection=MatchWinnerSelection.DRAW),
                    "3.0",
                    KICKOFF - timedelta(hours=3),
                ),
            ]
        )

        assert bookmaker_implied_probabilities(fid, odds, as_of=PREDICTION_TIME) is None

    def test_a_quote_for_a_different_fixture_or_market_is_ignored(
        self,
        fixture_id: Callable[[str], CanonicalId],
        odds: RecordRepository[OddsQuote],
        make_odds_quote: Callable[..., OddsQuote],
    ) -> None:
        fid = fixture_id("Arsenal-Chelsea")
        other_fixture = fixture_id("Liverpool-Everton")
        odds.add_all(
            [
                make_odds_quote(
                    fid,
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.0",
                    KICKOFF - timedelta(hours=3),
                ),
                make_odds_quote(
                    fid,
                    MatchWinnerRunner(selection=MatchWinnerSelection.DRAW),
                    "3.0",
                    KICKOFF - timedelta(hours=3),
                ),
                make_odds_quote(
                    fid,
                    MatchWinnerRunner(selection=MatchWinnerSelection.AWAY),
                    "4.0",
                    KICKOFF - timedelta(hours=3),
                ),
                # A quote for a different fixture: must not be mistaken for
                # this fixture's away price.
                make_odds_quote(
                    other_fixture,
                    MatchWinnerRunner(selection=MatchWinnerSelection.AWAY),
                    "1.5",
                    KICKOFF - timedelta(hours=3),
                ),
                # A non-Match-Winner market on this fixture: must not be
                # mistaken for a Match Winner selection.
                make_odds_quote(
                    fid,
                    OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER),
                    "1.9",
                    KICKOFF - timedelta(hours=3),
                ),
            ]
        )

        probs = bookmaker_implied_probabilities(fid, odds, as_of=PREDICTION_TIME)

        assert probs is not None
        raw_total = 1 / 2.0 + 1 / 3.0 + 1 / 4.0
        assert probs.away == pytest.approx((1 / 4.0) / raw_total)

    def test_uses_the_latest_quote_per_selection_as_of_the_cutoff(
        self,
        fixture_id: Callable[[str], CanonicalId],
        odds: RecordRepository[OddsQuote],
        make_odds_quote: Callable[..., OddsQuote],
    ) -> None:
        fid = fixture_id("Arsenal-Chelsea")
        home = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
        odds.add_all(
            [
                make_odds_quote(fid, home, "2.5", KICKOFF - timedelta(hours=5)),
                make_odds_quote(
                    fid, home, "2.0", KICKOFF - timedelta(hours=3)
                ),  # latest, before cutoff
                make_odds_quote(
                    fid,
                    MatchWinnerRunner(selection=MatchWinnerSelection.DRAW),
                    "3.0",
                    KICKOFF - timedelta(hours=3),
                ),
                make_odds_quote(
                    fid,
                    MatchWinnerRunner(selection=MatchWinnerSelection.AWAY),
                    "4.0",
                    KICKOFF - timedelta(hours=3),
                ),
            ]
        )

        probs = bookmaker_implied_probabilities(fid, odds, as_of=PREDICTION_TIME)

        assert probs is not None
        raw_total = 1 / 2.0 + 1 / 3.0 + 1 / 4.0
        assert probs.home == pytest.approx((1 / 2.0) / raw_total)


class TestEvaluateMatchWinnerSource:
    def test_computes_backtest_metrics_and_rps(
        self,
        fixture_id: Callable[[str], CanonicalId],
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
        make_odds_quote: Callable[..., OddsQuote],
    ) -> None:
        fid = fixture_id("Arsenal-Chelsea")
        results.add_all([make_match_result(fid, 2, 1, kickoff_utc=KICKOFF)])  # home win
        odds.add_all(
            [
                make_odds_quote(
                    fid,
                    MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
                    "2.0",
                    KICKOFF - timedelta(hours=3),
                ),
            ]
        )
        probabilities = {fid: MatchWinnerProbabilities(home=0.6, draw=0.25, away=0.15)}

        evaluation = evaluate_match_winner_source(
            "poisson_v1",
            probabilities,
            odds=odds,
            results=results,
            prediction_timestamp=PREDICTION_TIME,
        )

        assert evaluation.name == "poisson_v1"
        assert evaluation.fixture_count == 1
        # Three predictions (home/draw/away) went into the harness.
        assert evaluation.backtest.prediction_count == 3
        # Home actually won: RPS for [away=0.15, draw=0.25, home=0.6] vs
        # actual_index=2 (home).
        # i=0: cum_pred=0.15, cum_actual=0.0, diff^2=0.0225
        # i=1: cum_pred=0.40, cum_actual=0.0, diff^2=0.16
        # RPS = (0.0225 + 0.16) / 2 = 0.09125
        assert evaluation.mean_ranked_probability_score == pytest.approx(0.09125)

    def test_an_away_win_resolves_to_the_away_ordinal_index(
        self,
        fixture_id: Callable[[str], CanonicalId],
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
    ) -> None:
        fid = fixture_id("Arsenal-Chelsea")
        results.add_all([make_match_result(fid, 0, 2, kickoff_utc=KICKOFF)])  # away win
        probabilities = {fid: MatchWinnerProbabilities(home=0.2, draw=0.3, away=0.5)}

        evaluation = evaluate_match_winner_source(
            "poisson_v1",
            probabilities,
            odds=odds,
            results=results,
            prediction_timestamp=PREDICTION_TIME,
        )

        # ordered_for_rps() = (away=0.5, draw=0.3, home=0.2); actual_index=0
        # (away) since away won.
        assert evaluation.mean_ranked_probability_score == pytest.approx(
            ranked_probability_score((0.5, 0.3, 0.2), actual_index=0)
        )

    def test_a_draw_resolves_to_the_draw_ordinal_index(
        self,
        fixture_id: Callable[[str], CanonicalId],
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
        make_match_result: Callable[..., MatchResult],
    ) -> None:
        fid = fixture_id("Arsenal-Chelsea")
        results.add_all([make_match_result(fid, 1, 1, kickoff_utc=KICKOFF)])  # draw
        probabilities = {fid: MatchWinnerProbabilities(home=0.3, draw=0.4, away=0.3)}

        evaluation = evaluate_match_winner_source(
            "poisson_v1",
            probabilities,
            odds=odds,
            results=results,
            prediction_timestamp=PREDICTION_TIME,
        )

        assert evaluation.mean_ranked_probability_score == pytest.approx(
            ranked_probability_score([0.3, 0.4, 0.3], actual_index=1)
        )

    def test_raises_when_a_fixture_has_no_result(
        self,
        fixture_id: Callable[[str], CanonicalId],
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
    ) -> None:
        fid = fixture_id("Arsenal-Chelsea")
        probabilities = {fid: MatchWinnerProbabilities(home=0.6, draw=0.25, away=0.15)}

        with pytest.raises(RecordNotFoundError):
            evaluate_match_winner_source(
                "poisson_v1",
                probabilities,
                odds=odds,
                results=results,
                prediction_timestamp=PREDICTION_TIME,
            )

    def test_an_empty_probability_set_evaluates_to_zero_rps_and_no_predictions(
        self,
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
    ) -> None:
        evaluation = evaluate_match_winner_source(
            "poisson_v1", {}, odds=odds, results=results, prediction_timestamp=PREDICTION_TIME
        )

        assert evaluation.fixture_count == 0
        assert evaluation.mean_ranked_probability_score == 0.0
        assert evaluation.backtest.prediction_count == 0

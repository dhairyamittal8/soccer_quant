"""Integration test for soccer_quant.pricing.settlement: proves it composes
with the real M5 backtest engine end to end for Match Winner (the market
`backtest.engine.evaluate` actually produces a `PredictionOutcome` for),
and with real canonical schemas directly for Over/Under and Both Teams To
Score -- the two v1 markets `evaluate()` does not evaluate
(`backtest.engine`'s own module docstring: "M5 scope is Match Winner (1X2)
predictions only"), so `settle()` is exercised against real `Fixture`/
`MatchResult`/`Prediction` objects rather than `evaluate()`'s output for
those two.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from soccer_quant.backtest.engine import evaluate
from soccer_quant.core.markets import (
    BothTeamsToScoreRunner,
    BothTeamsToScoreSelection,
    MatchWinnerRunner,
    MatchWinnerSelection,
    OverUnderRunner,
    OverUnderSelection,
)
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.pricing.settlement import settle, settle_outcomes

# Test directories are not importable packages (`tests/conftest.py`'s own
# note), so this mirrors -- rather than imports -- `conftest.py`'s constant;
# `make_result`'s fixture already bakes the matching `KICKOFF` in.
PREDICTION_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class TestSettlementIntegrationMatchWinner:
    def test_settlement_composes_with_a_real_backtest_evaluation(
        self,
        sample_fixture: Fixture,
        make_result: Callable[[int, int], MatchResult],
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
    ) -> None:
        result = make_result(2, 1)
        quote = OddsQuote(
            fixture_id=sample_fixture.canonical_id,
            bookmaker="TestBook",
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            side=OddsSide.BACK,
            price=Decimal("2.00"),
            observed_at=PREDICTION_TIME - timedelta(minutes=10),
            ingested_at=PREDICTION_TIME - timedelta(minutes=5),
            sources=(
                SourceRef(
                    provider_id="test",
                    provider_native_id="home-odds",
                    retrieved_at=PREDICTION_TIME - timedelta(minutes=5),
                ),
            ),
        )

        odds.add_all([quote])
        results.add_all([result])

        prediction = Prediction(
            fixture_id=sample_fixture.canonical_id,
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.6,
            confidence=0.8,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )

        evaluation = evaluate([prediction], odds=odds, results=results)
        summary = settle_outcomes(evaluation.predictions, stake=Decimal("10"))

        assert summary.settled_count == 1
        assert summary.unsettled_count == 0
        bet = summary.settled[0]
        assert bet.won is True
        assert bet.price == Decimal("2.00")
        assert bet.gross_return == Decimal("20.00")
        assert summary.total_profit == Decimal("10.00")


class TestSettlementIntegrationOverUnderAndBtts:
    def test_over_under_settles_against_a_real_result(
        self, sample_fixture: Fixture, make_result: Callable[[int, int], MatchResult]
    ) -> None:
        result = make_result(2, 1)  # total 3

        prediction = Prediction(
            fixture_id=sample_fixture.canonical_id,
            runner=OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.55,
            confidence=0.7,
            feature_set="scoreline_matrix",
            feature_set_version="v1",
        )

        bet = settle(prediction, price=Decimal("1.90"), stake=Decimal("10"), result=result)

        assert bet.won is True
        assert bet.gross_return == Decimal("19.00")

    def test_both_teams_to_score_settles_against_a_real_result(
        self, sample_fixture: Fixture, make_result: Callable[[int, int], MatchResult]
    ) -> None:
        result = make_result(0, 2)  # only away scored

        prediction = Prediction(
            fixture_id=sample_fixture.canonical_id,
            runner=BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.NO),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.52,
            confidence=0.7,
            feature_set="scoreline_matrix",
            feature_set_version="v1",
        )

        bet = settle(prediction, price=Decimal("1.80"), stake=Decimal("10"), result=result)

        assert bet.won is True
        assert bet.gross_return == Decimal("18.00")

"""Integration test for soccer_quant.pricing.clv: proves it composes with the
real M5 backtest engine end to end -- `backtest.engine.evaluate`'s own
`PredictionOutcome` output feeding directly into `track_closing_line_value`,
against real canonical schemas (`Fixture`, `MatchResult`, `OddsQuote`), not
hand-built `PredictionOutcome`s. `overround.py`/`expected_value.py`'s own
integration test proved composition with real schemas for a stateless
computation; this is the equivalent proof for a computation that is itself
one milestone's output feeding directly into another's input.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.backtest.engine import evaluate
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.pricing.clv import track_closing_line_value

# Test directories are not importable packages (`tests/conftest.py`'s own
# note), so these mirror -- rather than import -- `conftest.py`'s constants;
# `make_result`'s fixture already bakes the matching `KICKOFF` in.
PREDICTION_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
KICKOFF = datetime(2026, 1, 1, 15, 0, tzinfo=UTC)


def _quote(
    fixture: Fixture, price: str, observed_at: datetime, *, bookmaker: str = "TestBook"
) -> OddsQuote:
    return OddsQuote(
        fixture_id=fixture.canonical_id,
        bookmaker=bookmaker,
        runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=observed_at,
        ingested_at=observed_at,
        sources=(
            SourceRef(provider_id="test", provider_native_id="home-odds", retrieved_at=observed_at),
        ),
    )


class TestClvIntegration:
    def test_clv_is_tracked_from_a_real_backtest_evaluation(
        self,
        sample_fixture: Fixture,
        make_result: Callable[[int, int], MatchResult],
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
    ) -> None:
        result = make_result(2, 1)
        signal_quote = _quote(sample_fixture, "2.50", PREDICTION_TIME - timedelta(minutes=10))
        closing_quote = _quote(sample_fixture, "2.00", KICKOFF - timedelta(minutes=1))

        odds.add_all([signal_quote, closing_quote])
        results.add_all([result])

        prediction = Prediction(
            fixture_id=sample_fixture.canonical_id,
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.55,
            confidence=0.8,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )

        evaluation = evaluate([prediction], odds=odds, results=results)
        summary = track_closing_line_value(evaluation.predictions, odds=odds, results=results)

        assert summary.tracked_count == 1
        assert summary.untracked_count == 0
        tracked = summary.tracked[0]
        assert tracked.signal_price == Decimal("2.50")
        assert tracked.closing_price == Decimal("2.00")
        assert tracked.clv == pytest.approx(2.50 / 2.00 - 1.0)
        assert tracked.clv > 0.0
        assert summary.mean_clv == pytest.approx(tracked.clv)
        assert summary.positive_clv_rate == pytest.approx(1.0)

    def test_a_price_unavailable_evaluation_outcome_stays_untracked(
        self,
        sample_fixture: Fixture,
        make_result: Callable[[int, int], MatchResult],
        odds: RecordRepository[OddsQuote],
        results: RecordRepository[MatchResult],
    ) -> None:
        """ADR-0010: a prediction the engine already marked `price_unavailable`
        (no eligible signal-time quote) has nothing for CLV to compare, and
        must not be silently paired with a closing quote anyway."""
        result = make_result(1, 1)
        # Only a closing-time quote exists -- ineligible as a signal-time
        # price under ADR-0010, so the engine marks this `price_unavailable`.
        closing_quote = _quote(sample_fixture, "2.00", KICKOFF)

        odds.add_all([closing_quote])
        results.add_all([result])

        prediction = Prediction(
            fixture_id=sample_fixture.canonical_id,
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            model_version="test-v1",
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.4,
            confidence=0.8,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )

        evaluation = evaluate([prediction], odds=odds, results=results)
        assert evaluation.predictions[0].price_unavailable is True

        summary = track_closing_line_value(evaluation.predictions, odds=odds, results=results)

        assert summary.tracked_count == 0
        assert summary.untracked_count == 1

"""Integration test for soccer_quant.pricing.expected_value: proves it
composes with real canonical schemas (`OddsQuote`, `MatchWinnerProbabilities`)
for real books, not only bare `Decimal`/`float` literals -- and that it is
genuinely market-agnostic, exercised here against both a 3-way Match
Winner book and a 2-way Over/Under 2.5 book for the same fixture, per
ADR-0003's v1 market list.

`expected_value.py` itself does no I/O and holds no repository dependency
(unlike the model-layer integration tests, which exist to prove
point-in-time correctness against real `RecordRepository` implementations)
-- its "integration surface" is composing with the real schemas the
pricing layer actually receives in practice, which is what this test
exercises.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import (
    BothTeamsToScoreRunner,
    BothTeamsToScoreSelection,
    MatchWinnerRunner,
    MatchWinnerSelection,
    OverUnderRunner,
    OverUnderSelection,
)
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities
from soccer_quant.pricing.expected_value import expected_values
from soccer_quant.pricing.overround import shin_overround_removal

PROVIDER_ID = "integration-test"
FIXTURE_ID = derive_canonical_id(EntityType.FIXTURE, "Arsenal-Chelsea-2026-03-01")
OBSERVED_AT = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def _quote(
    runner: MatchWinnerRunner | OverUnderRunner | BothTeamsToScoreRunner, price: str
) -> OddsQuote:
    return OddsQuote(
        fixture_id=FIXTURE_ID,
        bookmaker="IntegrationBook",
        runner=runner,
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=OBSERVED_AT,
        ingested_at=OBSERVED_AT,
        sources=(
            SourceRef(
                provider_id=PROVIDER_ID,
                provider_native_id=f"{FIXTURE_ID}-{runner.selection}",
                retrieved_at=OBSERVED_AT,
            ),
        ),
    )


class TestExpectedValueAgainstAMatchWinnerBook:
    def test_composes_with_real_odds_quotes_and_match_winner_probabilities(self) -> None:
        # A real book: three genuine OddsQuote records, one per selection,
        # in the same order MatchWinnerSelection iterates.
        quotes = {
            MatchWinnerSelection.HOME: _quote(
                MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "1.80"
            ),
            MatchWinnerSelection.DRAW: _quote(
                MatchWinnerRunner(selection=MatchWinnerSelection.DRAW), "3.60"
            ),
            MatchWinnerSelection.AWAY: _quote(
                MatchWinnerRunner(selection=MatchWinnerSelection.AWAY), "4.50"
            ),
        }
        prices = [quotes[selection].price for selection in MatchWinnerSelection]

        # A model that likes the away side more than the market does.
        model = MatchWinnerProbabilities(home=0.50, draw=0.24, away=0.26)
        model_probabilities = [model.home, model.draw, model.away]

        result = expected_values(model_probabilities, prices)

        assert len(result) == 3
        assert sum(outcome.market_probability for outcome in result) == pytest.approx(1.0)

        home, draw, away = result
        assert home.price == Decimal("1.80")
        assert draw.price == Decimal("3.60")
        assert away.price == Decimal("4.50")

        # The model's own edge on the away side is positive (it thinks
        # away is more likely than the de-vigged market does), and that
        # translates into a positive expected value at this price.
        assert away.edge > 0.0
        assert away.expected_value > 0.0

    def test_shin_and_proportional_agree_on_expected_value_for_a_real_book(self) -> None:
        prices = [Decimal("1.80"), Decimal("3.60"), Decimal("4.50")]
        model_probabilities = [0.50, 0.24, 0.26]

        proportional_result = expected_values(model_probabilities, prices)
        shin_result = expected_values(
            model_probabilities,
            prices,
            devig=lambda p: shin_overround_removal(p).probabilities,
        )

        for a, b in zip(proportional_result, shin_result, strict=True):
            assert a.expected_value == pytest.approx(b.expected_value)


class TestExpectedValueAgainstAnOverUnderBook:
    def test_composes_with_a_real_two_way_over_under_book(self) -> None:
        # ADR-0003's v1 Over/Under line: 2.5 goals.
        over = _quote(
            OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER), "2.10"
        )
        under = _quote(
            OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.UNDER), "1.75"
        )

        result = expected_values([0.55, 0.45], [over.price, under.price])

        assert len(result) == 2
        assert result[0].price == Decimal("2.10")
        assert result[1].price == Decimal("1.75")
        assert sum(outcome.market_probability for outcome in result) == pytest.approx(1.0)

    def test_composes_with_a_real_both_teams_to_score_book(self) -> None:
        yes = _quote(BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.YES), "1.95")
        no = _quote(BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.NO), "1.85")

        result = expected_values([0.48, 0.52], [yes.price, no.price])

        assert len(result) == 2
        assert sum(outcome.market_probability for outcome in result) == pytest.approx(1.0)

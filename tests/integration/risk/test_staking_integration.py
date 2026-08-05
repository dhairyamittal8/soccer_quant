"""Integration test for soccer_quant.risk.staking: proves it composes with
the real M11 pricing layer end to end -- `pricing.expected_value
.expected_values`'s own output feeding directly into a staking policy's
`propose_stake`, against a real multi-selection book (`OddsQuote` prices
and `overround.py`'s de-vigging), not a hand-built `ExpectedValue`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.pricing.expected_value import expected_values
from soccer_quant.risk.staking import FlatStaking, FractionalKelly, FullKelly

FIXTURE_ID = derive_canonical_id(EntityType.FIXTURE, "Arsenal-Chelsea-2026-03-01")
OBSERVED_AT = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def _quote(selection: MatchWinnerSelection, price: str) -> OddsQuote:
    runner = MatchWinnerRunner(selection=selection)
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
                provider_id="test",
                provider_native_id=f"{FIXTURE_ID}-{selection}",
                retrieved_at=OBSERVED_AT,
            ),
        ),
    )


class TestStakingIntegration:
    def test_kelly_policies_size_a_real_expected_value_book(self) -> None:
        quotes = {
            MatchWinnerSelection.HOME: _quote(MatchWinnerSelection.HOME, "1.80"),
            MatchWinnerSelection.DRAW: _quote(MatchWinnerSelection.DRAW, "3.60"),
            MatchWinnerSelection.AWAY: _quote(MatchWinnerSelection.AWAY, "4.50"),
        }
        prices = [quotes[selection].price for selection in MatchWinnerSelection]

        # A model that likes the away side more than the market does --
        # the same fixture M11's own expected_value integration test uses.
        model_probabilities = [0.50, 0.24, 0.26]
        book = expected_values(model_probabilities, prices)
        home, draw, away = book

        bankroll = Decimal("1000")
        assert away.expected_value > 0.0

        full_kelly_stake = FullKelly().propose_stake(away, bankroll=bankroll)
        quarter_kelly_stake = FractionalKelly(fraction=0.25).propose_stake(away, bankroll=bankroll)
        flat_stake = FlatStaking(fraction=Decimal("0.02")).propose_stake(away, bankroll=bankroll)

        assert full_kelly_stake > Decimal("0")
        assert quarter_kelly_stake == pytest.approx(full_kelly_stake * Decimal("0.25"))
        assert flat_stake == Decimal("20")

        # The market disagrees with the model on home/draw (negative edge
        # there), so Kelly proposes nothing on either -- flat stakes anyway.
        assert home.expected_value < 0.0 or draw.expected_value < 0.0
        losing_side = home if home.expected_value < 0.0 else draw
        assert FullKelly().propose_stake(losing_side, bankroll=bankroll) == Decimal("0")
        assert FlatStaking(fraction=Decimal("0.02")).propose_stake(
            losing_side, bankroll=bankroll
        ) == Decimal("20")

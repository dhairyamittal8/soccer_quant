"""Tests for soccer_quant.data.schemas.odds.

Odds carry the highest re-keying risk in the schema: they are the highest-volume
entity, and every field in their natural key is one that cannot be added later
without reprocessing history. The tests here pin what that key separates —
market, line, selection, side, source, and instant — because a collision
between two genuinely different quotes silently discards one of them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import (
    MatchWinnerRunner,
    MatchWinnerSelection,
    OverUnderRunner,
    OverUnderSelection,
    Runner,
)
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide

FIXTURE = derive_canonical_id(EntityType.FIXTURE, "arsenal-chelsea-2025-08-16")
OBSERVED = datetime(2025, 8, 16, 12, 0, tzinfo=UTC)
HOME = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)


def quote(
    source: SourceRef,
    ingested_at: datetime,
    *,
    runner: Runner = HOME,
    bookmaker: str = "pinnacle",
    side: OddsSide = OddsSide.BACK,
    price: str = "2.10",
    observed_at: datetime = OBSERVED,
    available_size: Decimal | None = None,
) -> OddsQuote:
    return OddsQuote(
        fixture_id=FIXTURE,
        bookmaker=bookmaker,
        runner=runner,
        side=side,
        price=Decimal(price),
        available_size=available_size,
        observed_at=observed_at,
        ingested_at=ingested_at,
        sources=(source,),
    )


class TestQuoteIdentity:
    def test_price_is_not_part_of_identity(self, source: SourceRef, ingested_at: datetime) -> None:
        # Two prices for the same runner from the same book at the same
        # instant is a contradiction. Giving them separate identities would
        # store both rather than surfacing the conflict.
        first = quote(source, ingested_at, price="2.10")
        second = quote(source, ingested_at, price="2.20")

        assert first.canonical_id == second.canonical_id

    def test_successive_observations_are_distinct_quotes(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # The property that makes odds a time series rather than a value: a
        # free-tier provider produces a series of length one, a paid provider
        # a long one, and no downstream query changes shape.
        earlier = quote(source, ingested_at, observed_at=OBSERVED)
        later = quote(source, ingested_at, observed_at=OBSERVED + timedelta(minutes=5))

        assert earlier.canonical_id != later.canonical_id

    def test_bookmakers_do_not_collide(self, source: SourceRef, ingested_at: datetime) -> None:
        pinnacle = quote(source, ingested_at, bookmaker="pinnacle")
        betfair = quote(source, ingested_at, bookmaker="betfair_exchange")

        assert pinnacle.canonical_id != betfair.canonical_id

    def test_back_and_lay_are_different_quotes(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # An exchange quotes both with a spread between them. Treating one as
        # derivable from the other would invent liquidity that never existed.
        back = quote(source, ingested_at, side=OddsSide.BACK)
        lay = quote(source, ingested_at, side=OddsSide.LAY)

        assert back.canonical_id != lay.canonical_id

    def test_selections_within_one_market_do_not_collide(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        home = quote(source, ingested_at, runner=HOME)
        away = quote(
            source, ingested_at, runner=MatchWinnerRunner(selection=MatchWinnerSelection.AWAY)
        )

        assert home.canonical_id != away.canonical_id

    def test_the_line_participates_in_identity(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # Without this, over 2.5 and over 3.5 from one book at one instant
        # would collide and one would be silently dropped.
        def over(line: str) -> OddsQuote:
            return quote(
                source,
                ingested_at,
                runner=OverUnderRunner(line=Decimal(line), selection=OverUnderSelection.OVER),
            )

        assert over("2.5").canonical_id != over("3.5").canonical_id

    def test_equivalent_line_spellings_produce_one_identity(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # One book quoting "2.50" and another "2.5" must not scatter one
        # market's prices across two keys.
        def over(line: str) -> OddsQuote:
            return quote(
                source,
                ingested_at,
                runner=OverUnderRunner(line=Decimal(line), selection=OverUnderSelection.OVER),
            )

        assert over("2.5").canonical_id == over("2.50").canonical_id

    def test_markets_do_not_collide_with_each_other(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        match_winner = quote(source, ingested_at, runner=HOME)
        over_under = quote(
            source,
            ingested_at,
            runner=OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER),
        )

        assert match_winner.canonical_id != over_under.canonical_id


class TestQuoteValidation:
    def test_price_must_exceed_evens(self, source: SourceRef, ingested_at: datetime) -> None:
        # Usually a fractional or American price read as decimal.
        with pytest.raises(ValidationError):
            quote(source, ingested_at, price="0.91")

    def test_side_defaults_to_back(self, source: SourceRef, ingested_at: datetime) -> None:
        # Every bookmaker quote is a back price; exchange adapters are the
        # only callers that must be explicit.
        assert quote(source, ingested_at).side is OddsSide.BACK

    def test_zero_available_size_is_distinct_from_unknown(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        # An exchange showing a price with no size is a real observation of an
        # untradeable price. Collapsing it to "unknown" would let a backtest
        # fill against it.
        untradeable = quote(source, ingested_at, available_size=Decimal("0"))
        unknown = quote(source, ingested_at, available_size=None)

        assert untradeable.available_size == Decimal("0")
        assert unknown.available_size is None

    def test_available_size_cannot_be_negative(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        with pytest.raises(ValidationError):
            quote(source, ingested_at, available_size=Decimal("-1"))

    def test_event_time_is_the_observation_instant(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        assert quote(source, ingested_at).event_time == OBSERVED

    def test_a_quote_round_trips_with_its_runner_type_intact(
        self, source: SourceRef, ingested_at: datetime
    ) -> None:
        original = quote(
            source,
            ingested_at,
            runner=OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.UNDER),
        )

        restored = OddsQuote.model_validate(original.model_dump())

        assert restored == original
        assert isinstance(restored.runner, OverUnderRunner)

"""Unit tests for the `market_odds` feature set.

`test_market_book.py` covers the join underneath; this file covers what the
feature columns mean, the definition's own contract, and the point-in-time
boundary that keeps the set pre-match.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from soccer_quant.core.identifiers import EntityType
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.data.feature_store.features import build, market_odds
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.feature_store.registry import (
    FeatureDefinition,
    FeatureDefinitionRepository,
)
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository

KICKOFF = datetime(2025, 8, 16, 14, 0, tzinfo=UTC)
FRIDAY = datetime(2025, 8, 15, 13, 0, tzinfo=UTC)
AS_OF = datetime(2025, 8, 15, 18, 0, tzinfo=UTC)
AFTER_KICKOFF = datetime(2025, 8, 20, 12, 0, tzinfo=UTC)


@pytest.fixture
def fixture(make_fixture: Callable[..., Fixture]) -> Fixture:
    return make_fixture("Arsenal", "Chelsea", KICKOFF, ingested_at=FRIDAY)


def compute(
    fixtures: RecordRepository[Fixture],
    odds: RecordRepository[OddsQuote],
    fixture: Fixture,
    *,
    as_of: datetime = AS_OF,
) -> dict[str, float] | None:
    values = market_odds.compute(
        PointInTimeView(fixtures, as_of),
        PointInTimeView(odds, as_of),
        fixture.canonical_id,
    )
    if values is None:
        return None
    # Every `market_odds` column is numeric; narrowing here once keeps the
    # arithmetic assertions below free of per-assertion casts.
    return {name: float(value) for name, value in values.items() if value is not None}


class TestDefinition:
    def test_it_is_fixture_scoped(self) -> None:
        assert market_odds.DEFINITION.entity_type is EntityType.FIXTURE

    def test_it_declares_both_source_entity_types(self) -> None:
        assert market_odds.DEFINITION.source_entity_types == (
            EntityType.FIXTURE,
            EntityType.ODDS_QUOTE,
        )

    def test_its_created_at_is_fixed_so_registration_is_idempotent(self) -> None:
        # Re-importing or rebuilding must produce an equal definition, or
        # `FeatureDefinitionRepository.register`'s immutability contract
        # would reject the second registration.
        assert FeatureDefinition(**market_odds.DEFINITION.model_dump()) == market_odds.DEFINITION

    def test_every_computed_column_is_declared(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert set(values) == set(market_odds.DEFINITION.feature_names)


class TestNothingComputable:
    def test_an_unknown_fixture_yields_no_row(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))

        assert compute(fixtures, odds, fixture) is None

    def test_a_fixture_with_no_odds_yields_no_row(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
    ) -> None:
        fixtures.add_all([fixture])

        assert compute(fixtures, odds, fixture) is None

    def test_a_fixture_with_only_an_incomplete_book_yields_no_row(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_odds_quote: Callable[..., OddsQuote],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all([make_odds_quote(fixture, "Bet365", MatchWinnerSelection.HOME, 1.85, FRIDAY)])

        assert compute(fixtures, odds, fixture) is None


class TestConsensusProbabilities:
    def test_they_sum_to_one(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))
        odds.add_all(make_book(fixture, "Pinnacle", (1.92, 3.75, 4.00), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        total = (
            values["consensus_prob_home"]
            + values["consensus_prob_draw"]
            + values["consensus_prob_away"]
        )
        assert total == pytest.approx(1.0)

    def test_a_single_book_reduces_to_its_own_devigged_probabilities(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Fair", (2.0, 4.0, 4.0), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["consensus_prob_home"] == pytest.approx(0.5)
        assert values["consensus_prob_draw"] == pytest.approx(0.25)
        assert values["consensus_prob_away"] == pytest.approx(0.25)

    def test_two_identical_books_average_to_the_same_answer_as_one(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))
        odds.add_all(make_book(fixture, "Pinnacle", (1.85, 3.60, 4.20), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["consensus_prob_home"] == pytest.approx(
            1 / 1.85 / (1 / 1.85 + 1 / 3.60 + 1 / 4.20)
        )

    def test_the_consensus_falls_between_the_two_books_it_averages(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        # One book strongly favours the home side, the other much less so.
        odds.add_all(make_book(fixture, "Bullish", (1.50, 4.00, 6.00), FRIDAY))
        odds.add_all(make_book(fixture, "Bearish", (2.50, 3.40, 2.80), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert 1 / 2.50 < values["consensus_prob_home"] < 1 / 1.50

    def test_a_fat_margin_book_does_not_inflate_the_consensus(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        # Both books hold the same *opinion* (probabilities in 2:1:1 ratio);
        # one simply charges far more for it. De-vigging before averaging is
        # what makes the consensus agree with both rather than land between
        # a fair book and an overpriced one.
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Fair", (2.0, 4.0, 4.0), FRIDAY))
        odds.add_all(make_book(fixture, "Greedy", (1.6, 3.2, 3.2), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["consensus_prob_home"] == pytest.approx(0.5)
        assert values["consensus_prob_draw"] == pytest.approx(0.25)


class TestOverroundAndBestPrice:
    def test_overround_is_averaged_across_books(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Fair", (2.0, 4.0, 4.0), FRIDAY))  # 0.00
        odds.add_all(make_book(fixture, "Greedy", (1.6, 3.2, 3.2), FRIDAY))  # 0.25

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["overround"] == pytest.approx(0.125)

    def test_best_price_is_the_maximum_across_books_per_selection(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        # The best of each column, which no single bookmaker offers as a set
        # -- that is the point of shopping the market.
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.40), FRIDAY))
        odds.add_all(make_book(fixture, "Pinnacle", (1.92, 3.50, 4.10), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["best_price_home"] == 1.92
        assert values["best_price_draw"] == 3.60
        assert values["best_price_away"] == 4.40

    def test_best_price_never_undercuts_any_individual_book(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.40), FRIDAY))
        odds.add_all(make_book(fixture, "Pinnacle", (1.92, 3.50, 4.10), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["best_price_home"] >= 1.85
        assert values["best_price_home"] >= 1.92


class TestDispersion:
    def test_book_count_counts_complete_books_only(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
        make_odds_quote: Callable[..., OddsQuote],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))
        odds.add_all(make_book(fixture, "Pinnacle", (1.92, 3.50, 4.10), FRIDAY))
        odds.add_all([make_odds_quote(fixture, "Partial", MatchWinnerSelection.HOME, 1.90, FRIDAY)])

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["book_count"] == 2

    def test_a_single_book_has_zero_spread(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["prob_spread_home"] == 0.0
        assert values["prob_spread_draw"] == 0.0
        assert values["prob_spread_away"] == 0.0

    def test_books_differing_only_in_margin_show_no_disagreement(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        # Charging more is not disagreeing about the outcome; comparing
        # after de-vigging is what keeps the two apart.
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Fair", (2.0, 4.0, 4.0), FRIDAY))
        odds.add_all(make_book(fixture, "Greedy", (1.6, 3.2, 3.2), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["prob_spread_home"] == pytest.approx(0.0)

    def test_genuine_disagreement_produces_a_positive_spread(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bullish", (1.50, 4.00, 6.00), FRIDAY))
        odds.add_all(make_book(fixture, "Bearish", (2.50, 3.40, 2.80), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["prob_spread_home"] > 0.1


class TestFavouriteMargin:
    def test_it_is_positive_when_the_home_side_is_favoured(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.50, 4.00, 6.00), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["favourite_margin"] > 0

    def test_it_is_negative_when_the_away_side_is_favoured(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (6.00, 4.00, 1.50), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["favourite_margin"] < 0

    def test_it_is_zero_for_a_symmetric_market(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (2.60, 3.40, 2.60), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["favourite_margin"] == pytest.approx(0.0)

    def test_it_equals_the_difference_of_the_two_consensus_columns(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["favourite_margin"] == pytest.approx(
            values["consensus_prob_home"] - values["consensus_prob_away"]
        )


class TestPointInTimeBoundary:
    def test_a_closing_quote_is_excluded_from_a_rebuild_long_after_kickoff(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        # The whole reason `compute` bounds on kickoff and not only on
        # `as_of`: a backfill runs long after the season, when `as_of`
        # alone would happily admit the closing line into a "pre-match"
        # feature set.
        ingest = datetime(2026, 1, 1, tzinfo=UTC)
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY, ingested_at=ingest))
        odds.add_all(make_book(fixture, "Bet365", (1.40, 4.50, 7.00), KICKOFF, ingested_at=ingest))

        values = compute(fixtures, odds, fixture, as_of=datetime(2026, 6, 1, tzinfo=UTC))

        assert values is not None
        assert values["best_price_home"] == 1.85

    def test_a_quote_observed_after_as_of_is_excluded_before_kickoff(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))
        later = datetime(2025, 8, 16, 9, 0, tzinfo=UTC)  # after AS_OF, before kickoff
        odds.add_all(make_book(fixture, "Bet365", (1.40, 4.50, 7.00), later))

        values = compute(fixtures, odds, fixture)

        assert values is not None
        assert values["best_price_home"] == 1.85

    def test_a_later_pre_kickoff_quote_is_used_once_as_of_has_caught_up(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        # The mirror of the test above: the bound moves with `as_of`, so
        # this is a genuine cutoff and not a blanket exclusion.
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))
        later = datetime(2025, 8, 16, 9, 0, tzinfo=UTC)
        odds.add_all(make_book(fixture, "Bet365", (1.40, 4.50, 7.00), later))

        values = compute(fixtures, odds, fixture, as_of=datetime(2025, 8, 16, 10, 0, tzinfo=UTC))

        assert values is not None
        assert values["best_price_home"] == 1.40

    def test_a_fixture_known_only_after_as_of_yields_no_row(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        make_fixture: Callable[..., Fixture],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        late = make_fixture("Arsenal", "Chelsea", KICKOFF, ingested_at=AFTER_KICKOFF)
        fixtures.add_all([late])
        odds.add_all(make_book(late, "Bet365", (1.85, 3.60, 4.20), FRIDAY))

        assert compute(fixtures, odds, late) is None


class TestBuildFeatureFrame:
    def test_it_builds_and_registers_through_the_shared_wiring(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        definitions: FeatureDefinitionRepository,
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        fixtures.add_all([fixture])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))

        frame = build.build_feature_frame(
            market_odds.DEFINITION,
            market_odds.compute,
            fixtures=fixtures,
            results=odds,
            definitions=definitions,
            entity_ids=[fixture.canonical_id],
            as_of=AS_OF,
        )

        assert frame.feature_set == market_odds.NAME
        assert frame.feature_set_version == market_odds.VERSION
        assert len(frame.rows) == 1
        assert definitions.get(market_odds.NAME, market_odds.VERSION) == market_odds.DEFINITION

    def test_a_fixture_with_no_market_is_omitted_from_the_frame(
        self,
        fixtures: RecordRepository[Fixture],
        odds: RecordRepository[OddsQuote],
        fixture: Fixture,
        definitions: FeatureDefinitionRepository,
        make_fixture: Callable[..., Fixture],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        unpriced = make_fixture("Liverpool", "Everton", KICKOFF, ingested_at=FRIDAY)
        fixtures.add_all([fixture, unpriced])
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))

        frame = build.build_feature_frame(
            market_odds.DEFINITION,
            market_odds.compute,
            fixtures=fixtures,
            results=odds,
            definitions=definitions,
            entity_ids=[fixture.canonical_id, unpriced.canonical_id],
            as_of=AS_OF,
        )

        assert [row.entity_id for row in frame.rows] == [fixture.canonical_id]

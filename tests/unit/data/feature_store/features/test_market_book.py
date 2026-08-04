"""Unit tests for `market_book`: the per-bookmaker Match Winner join and
the implied-probability arithmetic over it.

Split from `test_market_odds.py` for the same reason `test_match_history.py`
is split from the feature-set suites that use it — the join is shared
infrastructure, and its guarantees (completeness, back-only, event-time
bounding, determinism) are what every market feature rests on.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from soccer_quant.core.markets import (
    MatchWinnerSelection,
    OverUnderRunner,
    OverUnderSelection,
)
from soccer_quant.data.feature_store.features.market_book import (
    MATCH_WINNER_SELECTIONS,
    BookPrices,
    match_winner_books,
)
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.schemas.envelope import SourceRef
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.data.storage.ports import RecordRepository

KICKOFF = datetime(2025, 8, 16, 14, 0, tzinfo=UTC)
FRIDAY = datetime(2025, 8, 15, 13, 0, tzinfo=UTC)
"""A plausible pre-closing observation instant: the afternoon before."""

AS_OF = datetime(2025, 8, 15, 18, 0, tzinfo=UTC)


@pytest.fixture
def fixture(make_fixture: Callable[..., Fixture]) -> Fixture:
    return make_fixture("Arsenal", "Chelsea", KICKOFF, ingested_at=FRIDAY)


def view(odds: RecordRepository[OddsQuote], as_of: datetime = AS_OF) -> PointInTimeView[OddsQuote]:
    return PointInTimeView(odds, as_of)


class TestBookPricesArithmetic:
    def test_implied_probabilities_are_the_reciprocal_of_each_price(self) -> None:
        book = BookPrices(bookmaker="Bet365", prices=(2.0, 4.0, 5.0), observed_at=FRIDAY)

        assert book.implied_probabilities == (0.5, 0.25, 0.2)

    def test_overround_is_the_excess_over_one_not_the_raw_sum(self) -> None:
        # 0.5 + 0.25 + 0.2 = 0.95 -- a *negative* overround, which is what a
        # book with no margin at all would look like. The property must
        # report the excess so that "no margin" reads as 0.0.
        book = BookPrices(bookmaker="Bet365", prices=(2.0, 4.0, 5.0), observed_at=FRIDAY)

        assert book.overround == pytest.approx(-0.05)

    def test_a_fair_book_has_zero_overround(self) -> None:
        # 1/2 + 1/4 + 1/4 = 1.0 exactly.
        book = BookPrices(bookmaker="Fair", prices=(2.0, 4.0, 4.0), observed_at=FRIDAY)

        assert book.overround == pytest.approx(0.0)

    def test_a_real_book_has_positive_overround(self) -> None:
        book = BookPrices(bookmaker="Bet365", prices=(1.85, 3.60, 4.20), observed_at=FRIDAY)

        assert book.overround > 0.0

    def test_devigged_probabilities_sum_to_one(self) -> None:
        book = BookPrices(bookmaker="Bet365", prices=(1.85, 3.60, 4.20), observed_at=FRIDAY)

        assert sum(book.devigged_probabilities) == pytest.approx(1.0)

    def test_devigging_preserves_the_ordering_of_the_raw_probabilities(self) -> None:
        # Proportional removal scales every selection by the same constant,
        # so it can never reorder which outcome the book thinks likeliest.
        book = BookPrices(bookmaker="Bet365", prices=(1.85, 3.60, 4.20), observed_at=FRIDAY)

        raw_order = sorted(range(3), key=lambda i: book.implied_probabilities[i])
        devigged_order = sorted(range(3), key=lambda i: book.devigged_probabilities[i])
        assert raw_order == devigged_order

    def test_devigging_a_book_with_no_margin_changes_nothing(self) -> None:
        book = BookPrices(bookmaker="Fair", prices=(2.0, 4.0, 4.0), observed_at=FRIDAY)

        assert book.devigged_probabilities == pytest.approx(book.implied_probabilities)

    def test_selection_order_is_home_draw_away(self) -> None:
        assert MATCH_WINNER_SELECTIONS == (
            MatchWinnerSelection.HOME,
            MatchWinnerSelection.DRAW,
            MatchWinnerSelection.AWAY,
        )


class TestMatchWinnerBooks:
    def test_one_complete_book_is_assembled_from_three_quotes(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))

        books = match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF)

        assert len(books) == 1
        assert books[0].bookmaker == "Bet365"
        assert books[0].prices == (1.85, 3.60, 4.20)

    def test_an_incomplete_book_is_dropped_entirely(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_odds_quote: Callable[..., OddsQuote],
    ) -> None:
        # Two of three selections priced: no overround to measure, so the
        # book cannot be normalized and must not be half-represented.
        odds.add_all(
            [
                make_odds_quote(fixture, "Bet365", MatchWinnerSelection.HOME, 1.85, FRIDAY),
                make_odds_quote(fixture, "Bet365", MatchWinnerSelection.DRAW, 3.60, FRIDAY),
            ]
        )

        assert match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF) == []

    def test_a_complete_book_survives_alongside_an_incomplete_one(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_book: Callable[..., list[OddsQuote]],
        make_odds_quote: Callable[..., OddsQuote],
    ) -> None:
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))
        odds.add_all(
            [make_odds_quote(fixture, "Pinnacle", MatchWinnerSelection.HOME, 1.90, FRIDAY)]
        )

        books = match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF)

        assert [book.bookmaker for book in books] == ["Bet365"]

    def test_books_are_ordered_by_bookmaker_name(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        # Inserted out of order: the result must not depend on insertion.
        odds.add_all(make_book(fixture, "William Hill", (1.80, 3.70, 4.30), FRIDAY))
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))
        odds.add_all(make_book(fixture, "Pinnacle", (1.88, 3.65, 4.25), FRIDAY))

        books = match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF)

        assert [book.bookmaker for book in books] == ["Bet365", "Pinnacle", "William Hill"]

    def test_a_lay_quote_is_never_admitted(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_odds_quote: Callable[..., OddsQuote],
    ) -> None:
        # A lay price is a different position, not a cheaper back price;
        # admitting it would put a number in the consensus that nobody
        # could have backed at.
        selections = (
            MatchWinnerSelection.HOME,
            MatchWinnerSelection.DRAW,
            MatchWinnerSelection.AWAY,
        )
        odds.add_all(
            [
                make_odds_quote(fixture, "Betfair", selection, 2.0, FRIDAY, side=OddsSide.LAY)
                for selection in selections
            ]
        )

        assert match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF) == []

    def test_a_lay_book_does_not_contaminate_a_back_book_from_the_same_venue(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_book: Callable[..., list[OddsQuote]],
        make_odds_quote: Callable[..., OddsQuote],
    ) -> None:
        odds.add_all(make_book(fixture, "Betfair", (1.85, 3.60, 4.20), FRIDAY))
        odds.add_all(
            [
                make_odds_quote(
                    fixture,
                    "Betfair",
                    MatchWinnerSelection.HOME,
                    1.99,
                    FRIDAY,
                    side=OddsSide.LAY,
                )
            ]
        )

        books = match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF)

        assert len(books) == 1
        assert books[0].prices[0] == 1.85

    def test_another_fixtures_quotes_are_excluded(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_fixture: Callable[..., Fixture],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        other = make_fixture("Liverpool", "Everton", KICKOFF, ingested_at=FRIDAY)
        odds.add_all(make_book(other, "Bet365", (1.50, 4.00, 6.00), FRIDAY))

        assert match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF) == []

    def test_the_latest_quote_per_selection_wins(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        earlier = datetime(2025, 8, 14, 13, 0, tzinfo=UTC)
        odds.add_all(make_book(fixture, "Bet365", (2.10, 3.40, 3.60), earlier))
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))

        books = match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF)

        assert books[0].prices == (1.85, 3.60, 4.20)
        assert books[0].observed_at == FRIDAY

    def test_a_quote_observed_at_or_after_the_bound_is_excluded(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        # The bound is exclusive: a quote observed exactly at the cutoff is
        # not information available *before* it.
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), KICKOFF))

        assert match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF) == []

    def test_the_event_time_bound_holds_even_when_everything_is_already_known(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        # The regression this module exists to prevent: a season CSV lands
        # in one ingest, so the pre-closing and closing quotes share an
        # `ingested_at`. Knowledge time cannot separate them; only
        # `observed_at` can.
        ingest = datetime(2026, 1, 1, tzinfo=UTC)
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY, ingested_at=ingest))
        odds.add_all(make_book(fixture, "Bet365", (1.70, 3.90, 5.00), KICKOFF, ingested_at=ingest))

        long_after = PointInTimeView(odds, datetime(2026, 6, 1, tzinfo=UTC))
        books = match_winner_books(long_after, fixture.canonical_id, before=KICKOFF)

        assert books[0].prices == (1.85, 3.60, 4.20)

    def test_a_quote_not_yet_known_at_the_views_cutoff_is_excluded(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        # The other half of the guard: knowledge time still applies, so a
        # row this system had not ingested by `as_of` is invisible even
        # though its `observed_at` is in range.
        odds.add_all(
            make_book(
                fixture,
                "Bet365",
                (1.85, 3.60, 4.20),
                FRIDAY,
                ingested_at=datetime(2025, 8, 16, tzinfo=UTC),
            )
        )

        books = match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF)

        assert books == []

    def test_no_quotes_at_all_yields_no_books(
        self, fixture: Fixture, odds: RecordRepository[OddsQuote]
    ) -> None:
        assert match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF) == []

    def test_a_quote_on_another_market_is_ignored(
        self,
        fixture: Fixture,
        odds: RecordRepository[OddsQuote],
        make_book: Callable[..., list[OddsQuote]],
    ) -> None:
        # `OddsQuote` is keyed on a `Runner`, so one fixture's odds table
        # holds every market at once. Over/Under prices sit on a different
        # scale entirely; letting one through would corrupt the book it
        # landed in rather than merely widening it.
        #
        # Built directly rather than through `make_odds_quote`, which is
        # Match-Winner-only by design: `canonical_id` derives from the
        # runner, so patching the runner onto a finished record would leave
        # the two disagreeing.
        odds.add_all(make_book(fixture, "Bet365", (1.85, 3.60, 4.20), FRIDAY))
        odds.add_all(
            [
                OddsQuote(
                    fixture_id=fixture.canonical_id,
                    bookmaker="Bet365",
                    runner=OverUnderRunner(line=Decimal("2.5"), selection=OverUnderSelection.OVER),
                    price=Decimal("1.95"),
                    observed_at=FRIDAY,
                    ingested_at=FRIDAY,
                    sources=(
                        SourceRef(
                            provider_id="fake_provider",
                            provider_native_id=f"{fixture.canonical_id}-ou25",
                            retrieved_at=FRIDAY,
                        ),
                    ),
                )
            ]
        )

        books = match_winner_books(view(odds), fixture.canonical_id, before=KICKOFF)

        assert len(books) == 1
        assert books[0].prices == (1.85, 3.60, 4.20)

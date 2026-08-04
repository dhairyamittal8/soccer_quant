"""One fixture's pre-match Match Winner book, assembled per bookmaker from
`OddsQuote`, plus the implied-probability arithmetic over it.

The same role `match_history.py` plays for team form: the join and the
primitives, shared, so `market_odds.py` holds only the feature definitions.
§5.6 names the feature store as the only place permitted to join across
entities to produce model inputs, and a bookmaker's *book* — its three
Match Winner prices as one object — is that join: `OddsQuote` stores one
price per row, and no single row can tell you whether the market it belongs
to is complete or what its overround is.

Two things here are deliberately stricter than "read the odds table".

**Event time, not just knowledge time.** Every other feature module relies
on `PointInTimeView` alone for no-lookahead, because knowledge time is a
sufficient guard when facts arrive as they happen. Odds from a season CSV
do not: the whole file lands in one ingest, so a fixture's pre-closing and
closing quotes share an `ingested_at` and `PointInTimeView` cannot separate
them. `match_winner_books` therefore also bounds `observed_at`, the same
shape of extra guard `elo.py` needed against a same-day rating
recomputation. Without it a "pre-match" feature computed after kickoff
would quietly be built on the closing line.

**Back prices only.** `OddsSide` exists because a back and a lay price are
different prices for different positions (`schemas/odds.py`), so averaging
across both would produce a consensus of nothing in particular. Only
`BACK` is admitted here; an exchange's lay side is a separate market whose
features are its own problem to define.

Overround removal is proportional only, matching `models/evaluation.py`'s
comparator and for the same stated reason: ADR-0003's pricing layer (M11,
`ARCHITECTURE.md` §7) owns the real thing, Shin's method included, and
this milestone may not implement it early. What a feature module needs is
a defensible normalization of the market's own opinion, not the pricing
layer's.

That leaves `models/evaluation.bookmaker_implied_probabilities` sharing
three lines of normalization with `BookPrices.devigged_probabilities`,
which was considered for extraction and deliberately left alone: the two
aggregate *different things*. That comparator takes the latest quote per
selection across all bookmakers at once — a looser rule, adopted
knowingly in M6 — while this module keeps each bookmaker's book separate
because dispersion between books is itself a feature. Unifying them would
mean changing one of those rules to match the other, which is a behaviour
change to a shipped milestone dressed up as a refactor. When M11 builds
the real overround removal, both become its callers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide

MATCH_WINNER_SELECTIONS: Final = (
    MatchWinnerSelection.HOME,
    MatchWinnerSelection.DRAW,
    MatchWinnerSelection.AWAY,
)
"""Fixed order, so every per-selection sequence this module produces lines
up positionally with every other without the caller re-sorting."""


@dataclass(frozen=True, slots=True)
class BookPrices:
    """One bookmaker's complete Match Winner book for one fixture.

    "Complete" is an invariant, not a hope: `match_winner_books` only
    constructs this when all three selections have a price, because an
    incomplete book has no overround to measure and no normalization to
    apply. A partial book is dropped rather than represented.
    """

    bookmaker: str
    prices: tuple[float, float, float]
    """Decimal prices, ordered by `MATCH_WINNER_SELECTIONS`."""

    observed_at: datetime
    """The latest `observed_at` among the three quotes — when this book, as
    a whole, was last known to be current."""

    @property
    def implied_probabilities(self) -> tuple[float, float, float]:
        """Raw `1 / price` per selection. Sums to more than 1 by the
        bookmaker's margin; `devigged_probabilities` is the version that
        sums to 1."""
        return (1.0 / self.prices[0], 1.0 / self.prices[1], 1.0 / self.prices[2])

    @property
    def overround(self) -> float:
        """The bookmaker's margin: raw implied probabilities summed, minus 1.

        Positive for any real book. Expressed as the excess rather than the
        raw sum so that "no margin" reads as 0.0.
        """
        return sum(self.implied_probabilities) - 1.0

    @property
    def devigged_probabilities(self) -> tuple[float, float, float]:
        """Implied probabilities scaled to sum to 1 (proportional overround
        removal).

        The denominator is `1 + overround`, which `DecimalOdds`' own `> 1`
        constraint keeps strictly positive — every price is finite and
        greater than 1, so no book reaching here can sum to zero.
        """
        total = sum(self.implied_probabilities)
        return (
            self.implied_probabilities[0] / total,
            self.implied_probabilities[1] / total,
            self.implied_probabilities[2] / total,
        )


def match_winner_books(
    odds: PointInTimeView[OddsQuote],
    fixture_id: CanonicalId,
    *,
    before: datetime,
) -> list[BookPrices]:
    """Every complete Match Winner back book for `fixture_id`, one per
    bookmaker, built from the latest quote per selection observed strictly
    before `before`.

    Ordered by bookmaker name so the result is deterministic — several
    features over it are order-independent aggregates, but `book_count` and
    any future per-book column would not be, and a feature frame that
    varies between identical rebuilds is not reproducible.

    Args:
        odds: Point-in-time view bounding which quotes are *known*.
        fixture_id: The fixture whose market to assemble.
        before: Exclusive upper bound on `observed_at` — see this module's
            docstring for why knowledge time alone is not enough here.
    """
    latest: dict[str, dict[MatchWinnerSelection, OddsQuote]] = {}
    for quote in odds.iter_records():
        if quote.fixture_id != fixture_id or quote.side is not OddsSide.BACK:
            continue
        if not isinstance(quote.runner, MatchWinnerRunner):
            continue
        if quote.observed_at >= before:
            continue
        book = latest.setdefault(quote.bookmaker, {})
        current = book.get(quote.runner.selection)
        if current is None or quote.observed_at > current.observed_at:
            book[quote.runner.selection] = quote

    books = []
    for bookmaker in sorted(latest):
        quotes = latest[bookmaker]
        if len(quotes) < len(MATCH_WINNER_SELECTIONS):
            continue
        books.append(
            BookPrices(
                bookmaker=bookmaker,
                prices=(
                    float(quotes[MatchWinnerSelection.HOME].price),
                    float(quotes[MatchWinnerSelection.DRAW].price),
                    float(quotes[MatchWinnerSelection.AWAY].price),
                ),
                observed_at=max(quote.observed_at for quote in quotes.values()),
            )
        )
    return books

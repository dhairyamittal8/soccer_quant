"""Pre-match market state: what the bookmakers collectively thought of a
fixture before it kicked off, and how much they disagreed.

Fixture-scoped, like `elo.py` and `weather_impact.py` — one row per match,
computed from `Fixture` plus `OddsQuote` through `build.build_feature_frame`'s
existing generic, so this module adds no new build wiring.

The market's own probability is the strongest single predictor available to
a football model, which is exactly why it needs the most careful boundary.
Three things are deliberately *not* here:

- **Line movement.** football-data.co.uk publishes a pre-closing and a
  closing snapshot (`providers/football_data_co_uk.py`), so the movement
  between them is real data, not an invention — but the closing snapshot is
  observed at kickoff, so any movement feature is unavailable at every
  instant a pre-match model could actually use it. A column that is
  structurally `None` whenever it would be legitimate is not a feature.
- **Steam moves.** These need intra-day tick data. Two snapshots per
  fixture cannot express one, and no approximation of the timestamps
  changes that.
- **Closing Line Value.** CLV is a property of a *bet* against the closing
  line, not of a fixture, and `ARCHITECTURE.md` §7 places it in the pricing
  layer (M11) alongside expected value. It is not a feature-store column.

What remains is everything one multi-bookmaker snapshot genuinely supports:
the consensus opinion, the margin charged for it, the best price on offer,
and the dispersion between books.
"""

from __future__ import annotations

from datetime import UTC, datetime
from statistics import fmean

from soccer_quant.core.identifiers import CanonicalId, EntityType
from soccer_quant.data.feature_store.features.market_book import (
    BookPrices,
    match_winner_books,
)
from soccer_quant.data.feature_store.ports import FeatureValue, PointInTimeView
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture
from soccer_quant.data.schemas.odds import OddsQuote

NAME = "market_odds"
VERSION = "v1"

_DEFINED_AT = datetime(2026, 8, 4, 12, 0, tzinfo=UTC)
"""Fixed, not `datetime.now()` — see `recent_form._DEFINED_AT`'s docstring
for why: `FeatureDefinition` equality backs idempotent registration."""

_SELECTION_SUFFIXES = ("home", "draw", "away")
"""Column-name suffixes, positionally aligned with
`market_book.MATCH_WINNER_SELECTIONS`."""

DEFINITION = FeatureDefinition(
    name=NAME,
    version=VERSION,
    description=(
        "Pre-match Match Winner market state from all bookmakers quoting a "
        "fixture: proportionally de-vigged consensus probabilities, mean "
        "overround, best available price per selection, cross-bookmaker "
        "probability dispersion, and the number of complete books."
    ),
    entity_type=EntityType.FIXTURE,
    feature_names=(
        "book_count",
        "consensus_prob_home",
        "consensus_prob_draw",
        "consensus_prob_away",
        "overround",
        "best_price_home",
        "best_price_draw",
        "best_price_away",
        "prob_spread_home",
        "prob_spread_draw",
        "prob_spread_away",
        "favourite_margin",
    ),
    source_entity_types=(EntityType.FIXTURE, EntityType.ODDS_QUOTE),
    transformation_version="1",
    created_at=_DEFINED_AT,
)


def _consensus_probabilities(books: list[BookPrices]) -> tuple[float, float, float]:
    """Each selection's de-vigged probability averaged across books, then
    renormalized.

    Averaging three already-normalized books gives a vector that sums to 1
    to within floating-point error, not exactly; the renormalization is
    what makes "these three columns sum to 1" a guarantee a consumer can
    rely on rather than an accident of arithmetic.

    The mean is taken over de-vigged probabilities rather than over raw
    prices because a decimal-odds average is dominated by long-shot prices:
    a book quoting 15.0 on the away side moves a price average far more
    than it moves the market's actual opinion.
    """
    devigged = [book.devigged_probabilities for book in books]
    averaged = tuple(fmean(book[index] for book in devigged) for index in range(3))
    total = sum(averaged)
    return (averaged[0] / total, averaged[1] / total, averaged[2] / total)


def _probability_spreads(books: list[BookPrices]) -> tuple[float, float, float]:
    """Per selection, the widest disagreement between any two books, in
    de-vigged probability terms.

    Compared *after* de-vigging so that a book with an unusually fat margin
    does not register as disagreement about the outcome — it charges more,
    it does not think something different. 0.0 with a single book is the
    honest answer: one book cannot disagree with itself.
    """
    devigged = [book.devigged_probabilities for book in books]
    spreads = [
        max(book[index] for book in devigged) - min(book[index] for book in devigged)
        for index in range(3)
    ]
    return (spreads[0], spreads[1], spreads[2])


def compute(
    fixtures: PointInTimeView[Fixture],
    odds: PointInTimeView[OddsQuote],
    fixture_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    """Market features for `fixture_id`.

    Quotes are admitted only if observed strictly before *both* the view's
    `as_of` and the fixture's own kickoff. The kickoff bound is what keeps
    this a pre-match feature set when it is rebuilt long after the season
    ended — at which point `as_of` alone would happily admit the closing
    line (see `market_book`'s docstring).

    Returns:
        `None` if the fixture is not known as of the cutoff, or if no
        bookmaker has a complete pre-match book for it — nothing
        computable, not an error (`ports.py`'s `get_features` contract).
    """
    fixture = fixtures.get(fixture_id)
    if fixture is None:
        return None

    cutoff = min(odds.as_of, fixture.kickoff_utc)
    books = match_winner_books(odds, fixture_id, before=cutoff)
    if not books:
        return None

    consensus = _consensus_probabilities(books)
    spreads = _probability_spreads(books)

    values: dict[str, FeatureValue] = {
        "book_count": len(books),
        "overround": fmean(book.overround for book in books),
        # Home minus away consensus probability: a signed measure of how
        # strongly the market favours one side, and the one column here a
        # model can use without first differencing two others itself.
        "favourite_margin": consensus[0] - consensus[2],
    }
    for index, suffix in enumerate(_SELECTION_SUFFIXES):
        values[f"consensus_prob_{suffix}"] = consensus[index]
        # The best price is the one actually obtainable by shopping every
        # book in the snapshot, which is what an execution-realistic
        # backtest (§8.6) needs — not the consensus price, which no single
        # bookmaker was offering.
        values[f"best_price_{suffix}"] = max(book.prices[index] for book in books)
        values[f"prob_spread_{suffix}"] = spreads[index]

    return values

"""+EV bets: a bettable book's price against a no-vig consensus probability.

How the consensus is chosen, in order:

1. **Sharp**: a complete book from a configured sharp book (Pinnacle),
   de-vigged with Shin's method (`pricing.overround.shin_overround_removal`).
   Shin handles favourite-longshot bias better than proportional removal on
   3-way soccer markets. Labelled `sharp:<book>`.
2. **Fallback**: with no sharp book, the per-outcome median of the other
   bettable books' de-vigged probabilities, renormalized to sum to 1. It is
   computed leave-one-out (the book under evaluation is excluded) and needs
   `min_consensus_books` other books. Labelled `consensus:median(n)`.

EV is `p * price - 1`, via `pricing.expected_value.expected_values`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from statistics import median

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.scanner.books import EventInfo, MarketBook, group_by_market
from soccer_quant.arbforge.sizing import StakeDecision, size_ev_bet
from soccer_quant.core.exceptions import DomainError
from soccer_quant.pricing.expected_value import ExpectedValue, expected_values
from soccer_quant.pricing.overround import proportional_overround_removal, shin_overround_removal


@dataclass(frozen=True, slots=True)
class Consensus:
    probabilities: tuple[float, ...]
    source: str


@dataclass(frozen=True, slots=True)
class EvOpportunity:
    event: EventInfo
    market: str
    point: str
    bookmaker: str
    outcome: str
    price: Decimal
    fair_probability: float
    evaluation: ExpectedValue
    consensus_source: str
    sizing: StakeDecision
    suspect: bool = False
    """EV above `max_plausible_ev`: more likely a stale or erroneous price."""

    @property
    def expected_value(self) -> float:
        return self.evaluation.expected_value


def shin_devig(prices: Sequence[Decimal]) -> tuple[float, ...]:
    """Shin's method, falling back to proportional removal for a book whose
    margin is too small (or negative) for Shin's model to have a root."""
    try:
        return tuple(shin_overround_removal(prices).probabilities)
    except DomainError:
        return proportional_overround_removal(prices)


def sharp_consensus(group: list[MarketBook], settings: ArbForgeSettings) -> Consensus | None:
    for sharp in settings.sharp_books:
        for book in group:
            if book.bookmaker == sharp:
                return Consensus(shin_devig(book.prices), f"sharp:{sharp}")
    return None


def median_consensus(others: list[MarketBook], min_books: int) -> Consensus | None:
    if len(others) < min_books:
        return None
    devigged = [shin_devig(b.prices) for b in others]
    raw = [median(col) for col in zip(*devigged, strict=True)]
    total = sum(raw)
    return Consensus(tuple(p / total for p in raw), f"consensus:median({len(others)})")


def find_ev_bets(books: list[MarketBook], settings: ArbForgeSettings) -> list[EvOpportunity]:
    bettable = set(settings.bettable_books)
    found: list[EvOpportunity] = []
    for (_, market, point), group in sorted(group_by_market(books).items()):
        sharp = sharp_consensus(group, settings)
        for book in (b for b in group if b.bookmaker in bettable):
            consensus = sharp or median_consensus(
                [b for b in group if b.bookmaker in bettable and b.bookmaker != book.bookmaker],
                settings.min_consensus_books,
            )
            if consensus is None:
                continue
            evaluations = expected_values(consensus.probabilities, book.prices, devig=shin_devig)
            for outcome, fair, evaluation in zip(
                book.outcomes, consensus.probabilities, evaluations, strict=True
            ):
                if evaluation.expected_value < settings.min_ev:
                    continue
                suspect = evaluation.expected_value > settings.max_plausible_ev
                sizing = size_ev_bet(evaluation, settings)
                if suspect:
                    # Zero before the fixture cap, so it can't take room from real bets.
                    sizing = replace(sizing, stake=Decimal(0), reason="suspect: implausible EV")
                found.append(
                    EvOpportunity(
                        event=book.event,
                        market=market,
                        point=point,
                        bookmaker=book.bookmaker,
                        outcome=outcome,
                        price=evaluation.price,
                        fair_probability=fair,
                        evaluation=evaluation,
                        consensus_source=consensus.source,
                        sizing=sizing,
                        suspect=suspect,
                    )
                )
    return sorted(found, key=lambda o: o.expected_value, reverse=True)

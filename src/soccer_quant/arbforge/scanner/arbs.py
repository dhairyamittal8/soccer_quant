"""Cross-book arbitrage: best bettable price per outcome, with `sum(1/price) < 1`.

Only `settings.bettable_books` take part. Sharp, reference-only books
(Pinnacle) are never legs, because they aren't where a paper bet is "placed".
Vig is accounted for by construction: quoted prices already include each
book's margin, so `S < 1` means the market is beatable after vig. Stake
rounding and minimum bets are then applied by `sizing.size_arb`, which
re-checks profit. An arb that dies after rounding is still reported, with
`alive=False`, so the cost of a small bankroll stays visible.
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.scanner.books import EventInfo, MarketBook, group_by_market
from soccer_quant.arbforge.sizing import ArbStakes, size_arb


@dataclass(frozen=True, slots=True)
class ArbLeg:
    outcome: str
    bookmaker: str
    price_book: MarketBook


@dataclass(frozen=True, slots=True)
class ArbOpportunity:
    event: EventInfo
    market: str
    point: str
    legs: tuple[ArbLeg, ...]
    sizing: ArbStakes
    suspect: tuple[str, ...] = ()
    """Outcomes whose leg price looks like a palpable error (likely voided)."""

    @property
    def margin(self) -> float:
        return self.sizing.theoretical_margin


def palpable_legs(legs: list[ArbLeg], group: list[MarketBook], deviation: float) -> tuple[str, ...]:
    """Outcomes whose leg implied probability is `deviation` (relative) below
    the median implied probability across every book quoting the market."""
    out = []
    for leg in legs:
        implied = [float(1 / b.price_of(leg.outcome)) for b in group]
        consensus = median(implied)
        mine = float(1 / leg.price_book.price_of(leg.outcome))
        if len(implied) >= 3 and mine < consensus * (1 - deviation):
            out.append(leg.outcome)
    return tuple(out)


def find_arbs(books: list[MarketBook], settings: ArbForgeSettings) -> list[ArbOpportunity]:
    bettable = set(settings.bettable_books)
    found: list[ArbOpportunity] = []
    for (_, market, point), group in sorted(group_by_market(books).items()):
        candidates = [b for b in group if b.bookmaker in bettable]
        if len(candidates) < 2:
            continue
        outcomes = candidates[0].outcomes
        legs = []
        for outcome in outcomes:
            # Tie-break on bookmaker name so the result is deterministic.
            best = max(candidates, key=lambda b: (b.price_of(outcome), b.bookmaker))
            legs.append(ArbLeg(outcome=outcome, bookmaker=best.bookmaker, price_book=best))
        prices = [leg.price_book.price_of(leg.outcome) for leg in legs]
        sizing = size_arb(prices, settings)
        if sizing.implied_sum >= 1 or sizing.theoretical_margin < settings.min_arb_margin:
            continue
        found.append(
            ArbOpportunity(
                event=candidates[0].event,
                market=market,
                point=point,
                legs=tuple(legs),
                sizing=sizing,
                suspect=palpable_legs(legs, group, settings.palpable_deviation),
            )
        )
    return sorted(found, key=lambda a: a.margin, reverse=True)

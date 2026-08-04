"""Expected value: a model's probability against a bookmaker's actual
price, for every selection in one book.

`docs/ARCHITECTURE.md` §7: "expected value versus the model's probability."

**The payout side of EV must use the raw, quoted price — never a de-vigged
one.** A bet settles at the price actually on offer; a de-vigged "fair"
probability is not a price anyone will pay you at, so using it in the
payout calculation would price a bet nobody could place. This is not a
design choice this module gets to make differently — `expected_value`
below is always `model_probability * float(price) - 1.0`, the standard
per-unit-staked expectation for a decimal-odds back bet, computed from the
*raw* price alone.

What genuinely depends on `overround.py` (Commit 1) is the other half of
what this module returns: `market_probability`, the book's de-vigged
implied probability for the same selection, and `edge`, the model's
disagreement with it (`model_probability - market_probability`). Removing
the bookmaker's margin first is what makes that comparison meaningful — a
raw implied probability sums to the book's overround, not 1, so comparing
a model's probability against a *raw* implied probability would partly be
comparing against the bookmaker's margin rather than their genuine
opinion. `expected_values` takes every selection's price in the book
together for exactly this reason: overround removal is a whole-book
operation (`overround.py`'s own functions all take a full
`Sequence[DecimalOdds]`), so there is no way to produce a meaningful
`market_probability` for one selection in isolation.

Defaults to `proportional_overround_removal` — the simplest method, and
the one every existing comparator in this codebase already uses
(`overround.py`'s own docstring). `shin_overround_removal` returns a
richer `ShinDevig` (probabilities plus the fitted `z`) rather than a bare
sequence, so using it here is one line at the call site
(`lambda prices: shin_overround_removal(prices).probabilities`) rather
than a second code path in this module.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.types import DecimalOdds
from soccer_quant.pricing.overround import proportional_overround_removal


@dataclass(frozen=True, slots=True)
class ExpectedValue:
    """One selection's expected value against the book it was priced in."""

    model_probability: float
    market_probability: float
    """This selection's de-vigged implied probability -- the book's own
    opinion, with its margin removed."""
    price: DecimalOdds
    """The raw, quoted price `expected_value` is computed against."""
    expected_value: float
    """Expected profit per unit staked at `price`, using `model_probability`:
    `model_probability * price - 1`. Positive means the model's
    probability implies a profitable bet at this price; negative means the
    price does not compensate for the model's own estimated risk."""
    edge: float
    """`model_probability - market_probability` -- the model's
    disagreement with the book's own de-vigged opinion, in probability
    terms rather than money. A positive `expected_value` can still have a
    near-zero `edge` if the price simply has little margin; the two answer
    different questions and are both kept rather than one derived from the
    other after the fact.
    """


def expected_values(
    model_probabilities: Sequence[float],
    prices: Sequence[DecimalOdds],
    *,
    devig: Callable[[Sequence[DecimalOdds]], Sequence[float]] = proportional_overround_removal,
) -> tuple[ExpectedValue, ...]:
    """One `ExpectedValue` per selection in a book, pairing
    `model_probabilities` with `prices` positionally.

    Args:
        model_probabilities: This model's own probability for each
            selection, in the same order as `prices`. Not validated as a
            probability distribution here (no range or sum-to-1 check) --
            this module is market-agnostic (Match Winner, Over/Under, Both
            Teams To Score all pass through it identically), so it trusts
            the caller's own probability type to have already enforced
            that, the same boundary `MatchWinnerProbabilities`'s own
            `__post_init__` already is for the callers that have one.
        prices: One raw decimal price per selection, same order and same
            length as `model_probabilities` -- one complete book.
        devig: How to remove `prices`' overround to produce
            `market_probability`. Defaults to `proportional_overround_removal`;
            pass `lambda p: shin_overround_removal(p).probabilities` for
            Shin's method instead.

    Returns:
        One `ExpectedValue` per selection, in the input order.

    Raises:
        DomainError: If `model_probabilities` and `prices` have different
            lengths. `devig`'s own "at least two selections" requirement
            (`overround._require_book`) applies transitively -- a book too
            small to de-vig raises there, not redundantly here.
    """
    if len(model_probabilities) != len(prices):
        raise DomainError(
            "model_probabilities and prices must be the same length: got "
            f"{len(model_probabilities)} and {len(prices)}"
        )

    market_probabilities = devig(prices)
    return tuple(
        ExpectedValue(
            model_probability=model_probability,
            market_probability=market_probability,
            price=price,
            expected_value=model_probability * float(price) - 1.0,
            edge=model_probability - market_probability,
        )
        for model_probability, market_probability, price in zip(
            model_probabilities, market_probabilities, prices, strict=True
        )
    )

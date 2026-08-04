"""Implied probability extraction and overround removal: turning a
bookmaker's quoted prices for one complete book into genuine probabilities.

`docs/ARCHITECTURE.md` §7: "implied probability extraction, overround/vig
removal (proportional method, and Shin's method as the more theoretically
defensible option for markets with informed money)."

Market-agnostic by design: v1's three markets (Match Winner, Over/Under
2.5, Both Teams To Score, per ADR-0003) are a 3-way book and two 2-way
books respectively, and both methods below work for a book of any size
>= 2 -- so this module operates on `Sequence[DecimalOdds]`, one price per
selection in one complete book, not on any specific `Runner`/market type.
`models.evaluation.bookmaker_implied_probabilities` already does a
narrower version of the proportional method (Match-Winner-only, built as
a lightweight comparator for M6's own evaluation, explicitly documented
there as "not the pricing layer's own overround removal... built out in
its own milestone"); that function is untouched by this one, which is
that reserved pricing-layer implementation arriving on schedule.

**Proportional removal** scales each selection's raw implied probability
(`1 / price`) so the book sums to 1 -- the simplest, most common devigging
method, and the one every existing comparator in this codebase already
uses. It assumes the bookmaker's margin is spread proportionally across
every selection in proportion to its own raw implied probability, which
is not always true in practice: favourites are typically overpriced
relative to their true probability more than longshots are (the
"favourite-longshot bias"), which is exactly what Shin's method exists to
correct for.

**Shin's method** (Shin 1992, 1993) instead models the overround as coming
from a proportion `z` of "insider" money that always backs the eventual
winner, and solves for both `z` and the resulting true probabilities
jointly. For a fixed `z`, each selection's probability has the closed form

    p_i(z) = (sqrt(z^2 + 4*(1-z)*pi_i^2 / O) - z) / (2*(1-z))

where `pi_i = 1 / price_i` (this selection's raw implied probability) and
`O = sum(pi_i)` (the book's raw overround sum); `z` itself has no closed
form and is found by solving `sum_i p_i(z) = 1` numerically over `z` in
`[0, 1)`.

Validated here against https://github.com/mberk/shin's own published
worked examples (a well-regarded reference implementation; its README's
two concrete numerical cases are this module's own test fixtures) rather
than merely "it runs" -- `ARCHITECTURE.md` §8.5's evidentiary bar, applied
to pricing math the same way `models.dixon_coles.model.tau` is validated
against Dixon & Coles (1997)'s own published equations.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from scipy.optimize import brentq

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.types import DecimalOdds

_DEFAULT_TOLERANCE = 1e-12
"""Root-finding convergence tolerance for `z`, matching `mberk/shin`'s own
documented default -- there is no principled "correct" tolerance for this
problem, so matching the reference this module is validated against is
the most defensible choice available."""

_DEFAULT_MAX_ITERATIONS = 1000
"""Matches `mberk/shin`'s own documented default, for the same reason as
`_DEFAULT_TOLERANCE`."""


def _require_book(prices: Sequence[DecimalOdds]) -> None:
    if len(prices) < 2:
        raise DomainError(f"a book needs at least two selections to de-vig, got {len(prices)}")


def raw_implied_probabilities(prices: Sequence[DecimalOdds]) -> tuple[float, ...]:
    """`1 / price` per selection, in the order given.

    Sums to the book's overround (`> 1` for a real, priced-with-margin
    book; exactly `1` only for a theoretical zero-margin book) -- not
    itself a probability distribution. `proportional_overround_removal`/
    `shin_overround_removal` are what turn this into one.

    Raises:
        DomainError: If `prices` has fewer than two selections.
    """
    _require_book(prices)
    return tuple(1.0 / float(price) for price in prices)


def proportional_overround_removal(prices: Sequence[DecimalOdds]) -> tuple[float, ...]:
    """Each selection's raw implied probability, scaled so the book sums
    to exactly 1 -- proportional overround removal.

    Raises:
        DomainError: If `prices` has fewer than two selections.
    """
    raw = raw_implied_probabilities(prices)
    total = sum(raw)
    return tuple(value / total for value in raw)


@dataclass(frozen=True, slots=True)
class ShinDevig:
    """The result of Shin's method: the fitted insider-trading proportion
    `z` alongside the resulting probabilities.

    `z` is kept, not discarded, because it is itself a meaningful
    diagnostic -- how much of this book's margin Shin's model attributes
    to informed money, comparable across books and over time -- the same
    reason `DixonColesParameters` exposes its own fitted `rho` rather than
    only the scoreline probabilities it implies.
    """

    z: float
    probabilities: tuple[float, ...]


def _shin_probabilities(z: float, raw: Sequence[float], overround: float) -> tuple[float, ...]:
    """`p_i(z)` for every selection from Shin's closed form, at a fixed
    `z` -- not yet the `z` that makes the probabilities sum to 1."""
    return tuple(
        (math.sqrt(z**2 + 4.0 * (1.0 - z) * (value**2) / overround) - z) / (2.0 * (1.0 - z))
        for value in raw
    )


def _shin_total_minus_one(z: float, raw: Sequence[float], overround: float) -> float:
    """`sum_i p_i(z) - 1` -- the root-finding objective `shin_overround_removal`
    solves for `z`."""
    return sum(_shin_probabilities(z, raw, overround)) - 1.0


def shin_overround_removal(
    prices: Sequence[DecimalOdds],
    *,
    tolerance: float = _DEFAULT_TOLERANCE,
    max_iterations: int = _DEFAULT_MAX_ITERATIONS,
) -> ShinDevig:
    """Shin's (1992, 1993) method: solve for the insider-trading proportion
    `z` and the true probabilities it implies, jointly.

    Args:
        prices: One decimal price per selection, for one complete book.
        tolerance: Root-finding convergence tolerance on `z`.
        max_iterations: Maximum root-finding iterations.

    Returns:
        The fitted `ShinDevig`.

    Raises:
        DomainError: If `prices` has fewer than two selections, or if no
            root exists for `z` in `[0, 1)` for this book. At `z=0`,
            Shin's probabilities sum to `sqrt(overround)`, which exceeds 1
            for any book with genuine overround (`overround > 1`) -- so
            this only happens for a book with essentially no margin at
            all, where Shin's insider-trading model has nothing to
            attribute the (nonexistent) overround to.
    """
    _require_book(prices)
    raw = raw_implied_probabilities(prices)
    overround = sum(raw)

    lower, upper = 0.0, 1.0 - tolerance
    if (
        _shin_total_minus_one(lower, raw, overround) <= 0.0
        or _shin_total_minus_one(upper, raw, overround) >= 0.0
    ):
        raise DomainError(
            "shin_overround_removal found no valid z in [0, 1) for this book -- its "
            "overround may be too small (near zero-margin) for Shin's model to apply"
        )

    z = brentq(
        _shin_total_minus_one,
        lower,
        upper,
        args=(raw, overround),
        xtol=tolerance,
        maxiter=max_iterations,
    )
    probabilities = _shin_probabilities(z, raw, overround)
    return ShinDevig(z=z, probabilities=probabilities)

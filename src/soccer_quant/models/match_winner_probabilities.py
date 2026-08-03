"""A uniform Match Winner probability triple, so a Poisson-derived, Dixon-
Coles-derived, bookmaker-implied, or Elo-baseline-derived forecast can be
compared as the same shape regardless of source (`models.evaluation`'s
whole purpose).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.markets import MatchWinnerSelection

_SUM_TOLERANCE = 1e-6


@dataclass(frozen=True, slots=True)
class MatchWinnerProbabilities:
    """P(home win), P(draw), P(away win) for one fixture, from one source.

    Validated at construction — each component in [0, 1] and the three
    summing to 1 — so every consumer (`models.evaluation`,
    `ranked_probability_score`) can rely on having a genuine probability
    triple rather than re-checking it.
    """

    home: float
    draw: float
    away: float

    def __post_init__(self) -> None:
        for name, value in (("home", self.home), ("draw", self.draw), ("away", self.away)):
            if not (0.0 <= value <= 1.0):
                raise DomainError(f"{name} probability must be in [0, 1], got {value}")
        total = self.home + self.draw + self.away
        if not math.isclose(total, 1.0, abs_tol=_SUM_TOLERANCE):
            raise DomainError(f"match winner probabilities must sum to 1.0, got {total}")

    def probability(self, selection: MatchWinnerSelection) -> float:
        """This triple's probability for one selection."""
        if selection is MatchWinnerSelection.HOME:
            return self.home
        if selection is MatchWinnerSelection.DRAW:
            return self.draw
        return self.away

    def ordered_for_rps(self) -> tuple[float, float, float]:
        """(away, draw, home) — the away-to-home ordinal ordering
        `models.metrics.ranked_probability_score` is computed over.

        RPS treats its categories as ordered (a prediction close to the
        true category on that ordering is penalized less than one far from
        it), and away-draw-home is the natural "how decisively did the home
        side win" scale for a Match Winner outcome.
        """
        return (self.away, self.draw, self.home)

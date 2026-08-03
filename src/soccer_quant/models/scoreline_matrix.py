"""The score-line probability matrix, and the v1 market probabilities
derived from it.

docs/ARCHITECTURE.md §6.1 lists what each v1 market needs from the model
layer: Match Winner needs outcome probabilities over {home, draw, away},
Over/Under needs a total-goals distribution, Both Teams To Score needs a
joint scoreline distribution (or an explicit dependence assumption), and
Correct Score needs the full scoreline distribution itself. All four are
derivable from one joint P(home_goals=x, away_goals=y) grid, which is what
this module builds and exposes market probabilities over — shared by
`models.poisson` (call `build` with `rho=0.0`, the independence assumption
that model makes explicit by never fitting one) and `models.dixon_coles`
(call it with the fitted `rho`), rather than duplicated per model.

Model-agnostic on purpose: this module takes `(lambda_home, lambda_away,
rho)` as plain floats, not a `PoissonModel` or `DixonColesParameters`, so it
has no dependency on either model's fitting machinery — only on the two
numbers every goal-count model in this family ultimately produces.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.markets import V1_OVER_UNDER_LINE
from soccer_quant.core.types import Score
from soccer_quant.models.dixon_coles.model import tau
from soccer_quant.models.poisson.distribution import poisson_pmf

DEFAULT_MAX_GOALS = 10
"""The highest goal count either side's marginal is truncated at when
building the joint grid. Realistic football expected-goals values are well
under 5, so the Poisson tail beyond 10 goals is negligible; `build`
renormalizes over the truncated support regardless, so the truncation shows
up as a vanishingly small correction rather than an unaccounted-for gap.
"""


@dataclass(frozen=True, slots=True)
class ScorelineMatrix:
    """A joint P(home_goals=x, away_goals=y) grid, truncated at `max_goals`
    in each dimension and normalized to sum to 1 over that truncated
    support. `probabilities` keyed by `core.types.Score` — the same value
    type `CorrectScoreRunner.selection` and `MatchResult.full_time` use —
    so "the Correct Score market's probabilities" is exactly this mapping,
    not a value needing translation into it.
    """

    lambda_home: float
    lambda_away: float
    rho: float
    max_goals: int
    probabilities: Mapping[Score, float]

    def probability(self, home_goals: int, away_goals: int) -> float:
        """P(home_goals, away_goals), or 0.0 for a scoreline beyond
        `max_goals` in either dimension — vanishingly unlikely, not merely
        untracked, at the `lambda` values this grid is built for."""
        return self.probabilities.get(Score(home=home_goals, away=away_goals), 0.0)

    @property
    def home_win_probability(self) -> float:
        return sum(p for score, p in self.probabilities.items() if score.goal_margin > 0)

    @property
    def draw_probability(self) -> float:
        return sum(p for score, p in self.probabilities.items() if score.goal_margin == 0)

    @property
    def away_win_probability(self) -> float:
        return sum(p for score, p in self.probabilities.items() if score.goal_margin < 0)

    def over_probability(self, line: Decimal = V1_OVER_UNDER_LINE) -> float:
        """P(total goals > line). Defaults to the v1 Over/Under line
        (ADR-0003); `line` is otherwise unrestricted, since the joint grid
        this is computed over supports any total."""
        return sum(p for score, p in self.probabilities.items() if score.total_goals > line)

    def under_probability(self, line: Decimal = V1_OVER_UNDER_LINE) -> float:
        """P(total goals < line). For a half-integer line (v1's 2.5),
        `over_probability(line) + under_probability(line) == 1`; for a
        whole-number line the two leave a residual `P(total == line)`
        uncounted by either, matching `core.markets._line_settlement_rule`'s
        own push semantics for that case.
        """
        return sum(p for score, p in self.probabilities.items() if score.total_goals < line)

    @property
    def both_teams_to_score_probability(self) -> float:
        return sum(p for score, p in self.probabilities.items() if score.both_teams_scored)


def build(
    lambda_home: float,
    lambda_away: float,
    *,
    rho: float = 0.0,
    max_goals: int = DEFAULT_MAX_GOALS,
) -> ScorelineMatrix:
    """Build the joint scoreline probability grid for one fixture.

    Args:
        lambda_home: Home side's expected goals.
        lambda_away: Away side's expected goals.
        rho: The Dixon-Coles low-score correlation. `0.0` (the default)
            reduces `tau` to 1 everywhere, i.e. plain independent Poisson —
            the assumption `models.poisson` makes implicitly; pass a fitted
            `DixonColesParameters.rho` to apply the correction instead.
        max_goals: Truncate each side's goal count to `[0, max_goals]`.

    Returns:
        A `ScorelineMatrix` normalized to sum to 1 over the truncated grid.
        Normalizing is a deliberate departure from Dixon & Coles (1997)'s
        own un-renormalized formulation: their τ correction leaves the total
        probability mass only approximately 1 (the deviation is tiny at the
        small |rho| real fits produce, which is why the original paper does
        not bother), but a market probability matrix that does not sum to
        exactly 1 would silently misprice every market derived from it, so
        this module removes that approximation rather than inheriting it.

    Raises:
        DomainError: If `lambda_home` or `lambda_away` is negative (raised
            by `poisson_pmf`), or if every cell in the truncated grid comes
            out non-positive (only possible from a degenerate `rho` far
            outside any value a real fit would produce).
    """
    raw: dict[Score, float] = {}
    for x in range(max_goals + 1):
        for y in range(max_goals + 1):
            probability = (
                tau(x, y, lambda_home, lambda_away, rho)
                * poisson_pmf(x, lambda_home)
                * poisson_pmf(y, lambda_away)
            )
            raw[Score(home=x, away=y)] = max(probability, 0.0)

    total = sum(raw.values())
    if total <= 0.0:
        raise DomainError(
            "scoreline matrix has no positive probability mass anywhere in "
            f"the truncated grid (lambda_home={lambda_home}, lambda_away={lambda_away}, rho={rho})"
        )

    normalized = {score: probability / total for score, probability in raw.items()}
    return ScorelineMatrix(
        lambda_home=lambda_home,
        lambda_away=lambda_away,
        rho=rho,
        max_goals=max_goals,
        probabilities=MappingProxyType(normalized),
    )

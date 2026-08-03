"""Independent home/away goal-scoring-rate Poisson model.

docs/ARCHITECTURE.md §6: "independent home/away goal-scoring-rate model
(attack/defense strength ratings). Simple, interpretable, a sanity-check
baseline for Dixon-Coles." This is the classical ratio-based strength
estimation (sometimes attributed to Maher 1982): each team's attack and
defence strength is its own goal rate divided by the league-average goal
rate for the same venue side, so a strength of 1.0 means "exactly league
average" and the estimation has a closed form — no iterative fitting, unlike
`models.dixon_coles`, which replaces this with a jointly-estimated MLE fit.

Home and away are estimated separately throughout, because a team's
scoring and conceding rate at home is a materially different quantity from
its rate away (this is precisely the home-advantage effect the model exists
to capture) — collapsing the two into one venue-agnostic strength would
average that effect away before it ever reached `expected_goals`.

Pure mathematical implementation: nothing here performs I/O. `fit` consumes
`LeagueMatch` records already joined and point-in-time-filtered by
`data.feature_store.features.league_history` — the Feature Store's own join,
per §5.6 — so this module has no dependency on `RecordRepository` or any
other storage concept.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.data.feature_store.features.league_history import LeagueMatch


@dataclass(frozen=True, slots=True)
class TeamStrengths:
    """One team's attack/defence strength, relative to the league average.

    A value of 1.0 is exactly league average; 1.3 means 30% more goals (for
    attack) or goals conceded (for defence) than a league-average team at
    that venue side. Home and away are independent estimates, not a split of
    one combined figure.
    """

    attack_home: float
    defence_home: float
    attack_away: float
    defence_away: float


NEUTRAL_STRENGTHS = TeamStrengths(
    attack_home=1.0, defence_home=1.0, attack_away=1.0, defence_away=1.0
)
"""League-average strength on every axis, used for a team with no fitted
history on one or both venue sides (e.g. newly promoted). Falling back to
"exactly average" rather than raising keeps `expected_goals` total for every
team pairing the fitted league covers, at the cost of a wider error for the
unrated side until that team accumulates its own history — the same
trade-off `home_away.py`'s per-side `None` features accept, expressed here as
a neutral value because a Poisson rate cannot itself be `None`.
"""


@dataclass(frozen=True, slots=True)
class PoissonModel:
    """A fitted independent Poisson model: league scoring baselines plus one
    `TeamStrengths` per team seen during fitting."""

    league_avg_home_goals: float
    league_avg_away_goals: float
    team_strengths: Mapping[CanonicalId, TeamStrengths]

    def expected_goals(
        self, home_team_id: CanonicalId, away_team_id: CanonicalId
    ) -> tuple[float, float]:
        """(λ_home, λ_away): each side's expected goals for this fixture.

        λ_home = league_avg_home_goals * home team's home attack * away
        team's away defence, and symmetrically for λ_away — the standard
        independent-Poisson combination, where a stronger attack or a
        weaker defence each push the expectation up. Teams absent from
        `team_strengths` (unseen during fitting) use `NEUTRAL_STRENGTHS`.
        """
        home = self.team_strengths.get(home_team_id, NEUTRAL_STRENGTHS)
        away = self.team_strengths.get(away_team_id, NEUTRAL_STRENGTHS)
        lambda_home = self.league_avg_home_goals * home.attack_home * away.defence_away
        lambda_away = self.league_avg_away_goals * away.attack_away * home.defence_home
        return lambda_home, lambda_away


def _mean(values: Sequence[int]) -> float | None:
    """The arithmetic mean of `values`, or `None` if there are none to average."""
    if not values:
        return None
    return sum(values) / len(values)


def _ratio(numerator: float | None, denominator: float) -> float:
    """`numerator / denominator`, or 1.0 (league average) if `numerator` is
    `None` — a team with no matches on this venue side has no observed rate
    to compare, so it is treated as average on that side rather than
    excluded from the fitted model entirely."""
    if numerator is None:
        return 1.0
    return numerator / denominator


def fit(matches: Sequence[LeagueMatch]) -> PoissonModel:
    """Fit league-average goal rates and per-team attack/defence strengths.

    Args:
        matches: Finished matches to fit on, in any order — typically
            `data.feature_store.features.league_history.league_match_history`'s
            output for one competition/season as of some point-in-time cutoff.
            Every team appearing in `matches` receives a `TeamStrengths`;
            fixtures involving any other team fall back to
            `NEUTRAL_STRENGTHS` at prediction time.

    Returns:
        A `PoissonModel` whose `league_avg_home_goals`/`league_avg_away_goals`
        are the simple means over `matches`, and whose per-team strengths are
        each team's own venue-side goal rate divided by that league average.

    Raises:
        DomainError: If `matches` is empty — there is no league average to
            normalize against, so nothing is estimable.
    """
    if not matches:
        raise DomainError("cannot fit a Poisson model with no match history")

    league_avg_home_goals = sum(match.home_goals for match in matches) / len(matches)
    league_avg_away_goals = sum(match.away_goals for match in matches) / len(matches)

    team_ids = {match.home_team_id for match in matches} | {match.away_team_id for match in matches}

    strengths: dict[CanonicalId, TeamStrengths] = {}
    for team_id in team_ids:
        home_matches = [match for match in matches if match.home_team_id == team_id]
        away_matches = [match for match in matches if match.away_team_id == team_id]

        strengths[team_id] = TeamStrengths(
            attack_home=_ratio(
                _mean([match.home_goals for match in home_matches]), league_avg_home_goals
            ),
            defence_home=_ratio(
                _mean([match.away_goals for match in home_matches]), league_avg_away_goals
            ),
            attack_away=_ratio(
                _mean([match.away_goals for match in away_matches]), league_avg_away_goals
            ),
            defence_away=_ratio(
                _mean([match.home_goals for match in away_matches]), league_avg_home_goals
            ),
        )

    return PoissonModel(
        league_avg_home_goals=league_avg_home_goals,
        league_avg_away_goals=league_avg_away_goals,
        team_strengths=MappingProxyType(strengths),
    )

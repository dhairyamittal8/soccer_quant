"""Tests for soccer_quant.models.poisson.model.

Pure math over `LeagueMatch` records — no repositories, no point-in-time
plumbing (that belongs to `league_history`'s own test suite). What matters
here: league averages are correct, per-team strengths are correctly
normalized against them, `expected_goals` combines attack/defence in the
right direction, and the "league average" claim actually holds.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.data.feature_store.features.league_history import LeagueMatch
from soccer_quant.models.poisson.model import NEUTRAL_STRENGTHS, fit

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _team(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.TEAM, name)


def _match(home: str, away: str, home_goals: int, away_goals: int) -> LeagueMatch:
    return LeagueMatch(
        fixture_id=derive_canonical_id(EntityType.FIXTURE, home, away, T0.date()),
        home_team_id=_team(home),
        away_team_id=_team(away),
        home_goals=home_goals,
        away_goals=away_goals,
        kickoff_utc=T0,
    )


class TestFit:
    def test_empty_match_history_raises(self) -> None:
        with pytest.raises(DomainError):
            fit([])

    def test_league_averages_are_simple_means(self) -> None:
        matches = [
            _match("Arsenal", "Chelsea", 2, 1),
            _match("Liverpool", "Everton", 0, 0),
        ]

        model = fit(matches)

        assert model.league_avg_home_goals == pytest.approx(1.0)  # (2 + 0) / 2
        assert model.league_avg_away_goals == pytest.approx(0.5)  # (1 + 0) / 2

    def test_a_team_seen_only_at_home_gets_neutral_away_strengths(self) -> None:
        matches = [
            _match("Arsenal", "Chelsea", 3, 0),
            _match("Liverpool", "Everton", 1, 1),
        ]

        model = fit(matches)

        arsenal = model.team_strengths[_team("Arsenal")]
        assert arsenal.attack_away == NEUTRAL_STRENGTHS.attack_away
        assert arsenal.defence_away == NEUTRAL_STRENGTHS.defence_away
        # The home side, by contrast, is fitted from a real observation.
        assert arsenal.attack_home != NEUTRAL_STRENGTHS.attack_home

    def test_a_symmetric_league_gives_every_team_average_strength(self) -> None:
        # Every team scores/concedes identically home and away: nothing
        # distinguishes any team from the league average.
        matches = [
            _match("Arsenal", "Chelsea", 1, 1),
            _match("Chelsea", "Arsenal", 1, 1),
            _match("Liverpool", "Everton", 1, 1),
            _match("Everton", "Liverpool", 1, 1),
        ]

        model = fit(matches)

        for strengths in model.team_strengths.values():
            assert strengths.attack_home == pytest.approx(1.0)
            assert strengths.defence_home == pytest.approx(1.0)
            assert strengths.attack_away == pytest.approx(1.0)
            assert strengths.defence_away == pytest.approx(1.0)

    def test_attack_home_is_normalized_to_the_league_average(self) -> None:
        """The defining property of the ratio method: the goals-weighted
        mean of `attack_home` across every team that played at home equals
        1.0 by construction, since each team's rate is divided by the same
        league average it collectively produced."""
        matches = [
            _match("Arsenal", "Chelsea", 3, 0),
            _match("Liverpool", "Everton", 1, 2),
            _match("Chelsea", "Arsenal", 0, 1),
            _match("Everton", "Liverpool", 2, 2),
        ]

        model = fit(matches)

        home_teams = [m.home_team_id for m in matches]
        weighted_sum = sum(model.team_strengths[team_id].attack_home for team_id in home_teams)
        assert weighted_sum / len(home_teams) == pytest.approx(1.0)

    def test_expected_goals_combines_attack_and_opponent_defence(self) -> None:
        matches = [
            _match("Arsenal", "Chelsea", 4, 0),
            _match("Chelsea", "Arsenal", 0, 4),
            _match("Liverpool", "Everton", 1, 1),
            _match("Everton", "Liverpool", 1, 1),
        ]
        model = fit(matches)

        lambda_home, lambda_away = model.expected_goals(_team("Arsenal"), _team("Everton"))

        arsenal = model.team_strengths[_team("Arsenal")]
        everton = model.team_strengths[_team("Everton")]
        expected_home = model.league_avg_home_goals * arsenal.attack_home * everton.defence_away
        expected_away = model.league_avg_away_goals * everton.attack_away * arsenal.defence_home
        assert lambda_home == pytest.approx(expected_home)
        assert lambda_away == pytest.approx(expected_away)
        # Arsenal thrash everyone at home; Everton is an average side away.
        assert lambda_home > lambda_away

    def test_a_team_unseen_during_fitting_falls_back_to_neutral_strengths(self) -> None:
        matches = [_match("Arsenal", "Chelsea", 2, 1)]
        model = fit(matches)

        lambda_home, lambda_away = model.expected_goals(_team("Wolves"), _team("Spurs"))

        assert lambda_home == pytest.approx(model.league_avg_home_goals)
        assert lambda_away == pytest.approx(model.league_avg_away_goals)

"""Tests for soccer_quant.models.match_winner_probabilities."""

from __future__ import annotations

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities


class TestConstruction:
    def test_a_valid_triple_constructs(self) -> None:
        probs = MatchWinnerProbabilities(home=0.5, draw=0.3, away=0.2)
        assert probs.home == 0.5

    def test_a_triple_not_summing_to_one_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            MatchWinnerProbabilities(home=0.5, draw=0.3, away=0.3)

    def test_a_component_above_one_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            MatchWinnerProbabilities(home=1.2, draw=-0.1, away=-0.1)

    def test_a_negative_component_is_rejected(self) -> None:
        with pytest.raises(DomainError):
            MatchWinnerProbabilities(home=-0.1, draw=0.6, away=0.5)


class TestProbability:
    def test_returns_the_matching_component(self) -> None:
        probs = MatchWinnerProbabilities(home=0.5, draw=0.3, away=0.2)
        assert probs.probability(MatchWinnerSelection.HOME) == 0.5
        assert probs.probability(MatchWinnerSelection.DRAW) == 0.3
        assert probs.probability(MatchWinnerSelection.AWAY) == 0.2


class TestOrderedForRps:
    def test_returns_away_draw_home(self) -> None:
        probs = MatchWinnerProbabilities(home=0.5, draw=0.3, away=0.2)
        assert probs.ordered_for_rps() == (0.2, 0.3, 0.5)

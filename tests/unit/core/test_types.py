"""Tests for soccer_quant.core.types.

These types exist so a constraint is enforced once, at construction, rather
than re-checked by every downstream caller that remembers to. The tests
therefore focus on what each type *rejects*, since that is the behaviour the
rest of the system is relying on when it skips its own checks.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import BaseModel, ValidationError

from soccer_quant.core.types import (
    Confidence,
    DateRange,
    DecimalOdds,
    MatchStatus,
    Score,
)


class _OddsHolder(BaseModel):
    """Minimal host model — annotated types only apply inside a model."""

    price: DecimalOdds


class _ConfidenceHolder(BaseModel):
    value: Confidence


class TestDecimalOdds:
    @pytest.mark.parametrize("price", ["1.01", "1.91", "2.5", "1000"])
    def test_accepts_plausible_quotes(self, price: str) -> None:
        assert _OddsHolder(price=Decimal(price)).price == Decimal(price)

    @pytest.mark.parametrize("price", ["1.0", "0.8", "0", "-2"])
    def test_rejects_prices_at_or_below_evens(self, price: str) -> None:
        # Decimal odds include the returned stake, so 1.0 means "risk your
        # stake to win nothing" and below it means a guaranteed loss. In
        # practice these values mean a fractional or American price was read
        # as decimal — a parsing bug worth failing on.
        with pytest.raises(ValidationError):
            _OddsHolder(price=Decimal(price))

    def test_preserves_the_quoted_value_exactly(self) -> None:
        # The reason this type is Decimal and not float: 1.91 has no exact
        # binary representation, and a value that drifts shows up as a
        # spurious odds-movement event in a series keyed on price.
        assert _OddsHolder(price=Decimal("1.91")).price == Decimal("1.91")


class TestConfidence:
    @pytest.mark.parametrize("value", [0.0, 0.5, 1.0])
    def test_accepts_the_unit_interval(self, value: float) -> None:
        assert _ConfidenceHolder(value=value).value == value

    @pytest.mark.parametrize("value", [-0.1, 1.1])
    def test_rejects_values_outside_the_unit_interval(self, value: float) -> None:
        with pytest.raises(ValidationError):
            _ConfidenceHolder(value=value)


class TestScore:
    def test_derives_the_quantities_each_market_settles_against(self) -> None:
        score = Score(home=3, away=1)

        assert score.total_goals == 4  # Over/Under
        assert score.goal_margin == 2  # Asian Handicap
        assert score.both_teams_scored is True  # BTTS

    def test_goal_margin_is_negative_for_an_away_win(self) -> None:
        assert Score(home=0, away=2).goal_margin == -2

    @pytest.mark.parametrize(
        ("home", "away", "expected"),
        [(0, 0, False), (1, 0, False), (0, 1, False), (1, 1, True)],
    )
    def test_both_teams_scored_requires_both(self, home: int, away: int, expected: bool) -> None:
        assert Score(home=home, away=away).both_teams_scored is expected

    def test_rejects_negative_goals(self) -> None:
        with pytest.raises(ValidationError):
            Score(home=-1, away=0)

    def test_is_frozen_and_hashable(self) -> None:
        # Hashable so a scoreline distribution can be keyed by Score;
        # frozen so a recorded result cannot drift from the record it came
        # from.
        score = Score(home=2, away=1)

        assert {score: 0.08}[Score(home=2, away=1)] == 0.08
        with pytest.raises(ValidationError):
            score.home = 5  # type: ignore[misc]

    def test_renders_readably(self) -> None:
        assert str(Score(home=2, away=1)) == "2-1"


class TestMatchStatus:
    @pytest.mark.parametrize(
        "status",
        [MatchStatus.FINISHED, MatchStatus.CANCELLED, MatchStatus.ABANDONED],
    )
    def test_terminal_statuses(self, status: MatchStatus) -> None:
        assert status.is_terminal is True

    @pytest.mark.parametrize(
        "status",
        [MatchStatus.SCHEDULED, MatchStatus.IN_PLAY, MatchStatus.POSTPONED],
    )
    def test_non_terminal_statuses(self, status: MatchStatus) -> None:
        assert status.is_terminal is False

    def test_only_finished_matches_count_as_played(self) -> None:
        # A postponed match must not be treated as a 0-0 draw, and an
        # abandoned one carries a scoreline whose validity is a
        # competition-rules question this layer does not decide.
        assert MatchStatus.FINISHED.has_countable_result is True
        for status in MatchStatus:
            if status is not MatchStatus.FINISHED:
                assert status.has_countable_result is False


class TestDateRange:
    def test_contains_is_inclusive_of_both_ends(self) -> None:
        season = DateRange(start=date(2025, 8, 1), end=date(2026, 5, 31))

        assert season.contains(date(2025, 8, 1)) is True
        assert season.contains(date(2026, 5, 31)) is True
        assert season.contains(date(2025, 12, 25)) is True
        assert season.contains(date(2026, 6, 1)) is False

    def test_a_single_day_range_is_valid(self) -> None:
        day = date(2025, 8, 16)

        assert DateRange(start=day, end=day).contains(day) is True

    def test_rejects_an_inverted_range(self) -> None:
        # An inverted range raises nowhere obvious — it quietly matches
        # nothing, so a fetch returns zero rows and a season looks empty.
        with pytest.raises(ValidationError, match="ends before it starts"):
            DateRange(start=date(2026, 5, 31), end=date(2025, 8, 1))

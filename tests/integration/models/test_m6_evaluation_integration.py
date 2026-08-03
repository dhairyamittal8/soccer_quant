"""End-to-end M6 Commit 4 integration test: fit the Poisson and Dixon-Coles
models on a small league's match history (via the Feature Store's
`league_match_history` join), build Match Winner probabilities for two held-
out fixtures, and evaluate all four probability sources this milestone adds
-- Poisson, Dixon-Coles, the bookmaker's own implied probabilities, and the
Elo baseline -- through the same M5 backtest harness, side by side.

Proves the whole M6 pipeline holds together against real canonical schemas,
the same role tests/integration/backtest/test_backtest_engine.py plays for
M5's engine alone.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.feature_store.features import elo as elo_feature
from soccer_quant.data.feature_store.features.league_history import league_match_history
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.observations import TeamRating
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.models import dixon_coles, poisson
from soccer_quant.models import elo_baseline as elo_baseline_model
from soccer_quant.models.evaluation import (
    bookmaker_implied_probabilities,
    evaluate_match_winner_source,
)
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities
from soccer_quant.models.scoreline_matrix import build as build_scoreline_matrix

PROVIDER_ID = "integration-test"
COMPETITION_ID = derive_canonical_id(EntityType.COMPETITION, "Integration League", "INT")
SEASON_ID = derive_canonical_id(EntityType.SEASON, COMPETITION_ID, "2025-2026")

TRAINING_START = datetime(2025, 8, 1, 15, 0, tzinfo=UTC)
EVAL_KICKOFF = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)
PREDICTION_TIME = EVAL_KICKOFF - timedelta(hours=2)
AS_OF = EVAL_KICKOFF + timedelta(days=1)
# A cutoff strictly between the last training fixture and the evaluation
# fixtures, so fitting the models sees only the training matches -- not the
# two held-out fixtures, which by design are also finished and in the same
# competition by the time AS_OF is reached.
TRAINING_AS_OF = TRAINING_START + timedelta(days=100)


class InMemoryRecordRepository[RecordT: CanonicalRecord]:
    """A minimal `RecordRepository[RecordT]` fake, matching the same shape
    every other test suite in this repository defines locally."""

    def __init__(self) -> None:
        self._records: list[RecordT] = []

    def add_all(self, records: Iterable[RecordT]) -> int:
        added = list(records)
        self._records.extend(added)
        return len(added)

    def get(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT | None:
        candidates = [
            r
            for r in self._records
            if r.canonical_id == canonical_id and (known_at is None or r.ingested_at <= known_at)
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda r: (r.record_version, r.ingested_at))

    def require(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT:
        record = self.get(canonical_id, known_at=known_at)
        assert record is not None
        return record

    def iter_records(self, *, known_at: datetime | None = None) -> Iterator[RecordT]:
        seen: set[CanonicalId] = set()
        for record in sorted(self._records, key=lambda r: r.ingested_at, reverse=True):
            if known_at is not None and record.ingested_at > known_at:
                continue
            if record.canonical_id in seen:
                continue
            seen.add(record.canonical_id)
            yield record


def _team_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.TEAM, name, "INT")


def _make_fixture(home: str, away: str, kickoff: datetime, tag: str) -> Fixture:
    return Fixture(
        competition_id=COMPETITION_ID,
        season_id=SEASON_ID,
        home_team_id=_team_id(home),
        away_team_id=_team_id(away),
        kickoff_utc=kickoff,
        status=MatchStatus.FINISHED,
        ingested_at=kickoff,
        sources=(
            SourceRef(
                provider_id=PROVIDER_ID,
                provider_native_id=f"{home}-{away}-{tag}",
                retrieved_at=kickoff,
            ),
        ),
    )


def _make_result(fixture: Fixture, home_goals: int, away_goals: int) -> MatchResult:
    return MatchResult(
        fixture_id=fixture.canonical_id,
        kickoff_utc=fixture.kickoff_utc,
        full_time=Score(home=home_goals, away=away_goals),
        status=MatchStatus.FINISHED,
        ingested_at=fixture.kickoff_utc,
        sources=(
            SourceRef(
                provider_id=PROVIDER_ID,
                provider_native_id=str(fixture.canonical_id),
                retrieved_at=fixture.kickoff_utc,
            ),
        ),
    )


def _make_rating(team: str, as_of: date, rating: float) -> TeamRating:
    when = datetime.combine(as_of, datetime.min.time(), tzinfo=UTC)
    return TeamRating(
        team_id=_team_id(team),
        rating_system="clubelo",
        as_of=as_of,
        rating=rating,
        ingested_at=when,
        sources=(
            SourceRef(
                provider_id=PROVIDER_ID, provider_native_id=f"{team}-{as_of}", retrieved_at=when
            ),
        ),
    )


def _make_quote(
    fixture: Fixture, selection: MatchWinnerSelection, price: str, observed_at: datetime
) -> OddsQuote:
    return OddsQuote(
        fixture_id=fixture.canonical_id,
        bookmaker="IntegrationBook",
        runner=MatchWinnerRunner(selection=selection),
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=observed_at,
        ingested_at=observed_at,
        sources=(
            SourceRef(
                provider_id=PROVIDER_ID,
                provider_native_id=f"{fixture.canonical_id}-{selection.value}",
                retrieved_at=observed_at,
            ),
        ),
    )


class TestM6EvaluationIntegration:
    def test_all_four_sources_evaluate_against_the_same_backtest_harness(self) -> None:
        # A deterministic double round-robin: Alpha and Bravo are the
        # league's strong sides (they beat everyone convincingly, including
        # each other split evenly); Charlie and Delta are weak.
        training_scores: dict[tuple[str, str], tuple[int, int]] = {
            ("Alpha", "Bravo"): (2, 1),
            ("Bravo", "Alpha"): (1, 2),
            ("Alpha", "Charlie"): (3, 0),
            ("Charlie", "Alpha"): (0, 2),
            ("Alpha", "Delta"): (2, 0),
            ("Delta", "Alpha"): (0, 3),
            ("Bravo", "Charlie"): (2, 0),
            ("Charlie", "Bravo"): (0, 1),
            ("Bravo", "Delta"): (3, 0),
            ("Delta", "Bravo"): (0, 2),
            ("Charlie", "Delta"): (1, 1),
            ("Delta", "Charlie"): (1, 1),
        }

        fixtures_repo = InMemoryRecordRepository[Fixture]()
        results_repo = InMemoryRecordRepository[MatchResult]()
        ratings_repo = InMemoryRecordRepository[TeamRating]()
        odds_repo = InMemoryRecordRepository[OddsQuote]()

        day = 0
        for (home, away), (home_goals, away_goals) in training_scores.items():
            kickoff = TRAINING_START + timedelta(days=day)
            fixture = _make_fixture(home, away, kickoff, tag=f"train-{day}")
            fixtures_repo.add_all([fixture])
            results_repo.add_all([_make_result(fixture, home_goals, away_goals)])
            day += 7

        # Elo ratings, one snapshot per team, safely before the evaluation
        # fixtures' kickoff, reflecting the same relative strength the
        # training results encode.
        rating_by_team = {"Alpha": 1650.0, "Bravo": 1600.0, "Charlie": 1480.0, "Delta": 1450.0}
        for team, rating in rating_by_team.items():
            ratings_repo.add_all([_make_rating(team, date(2026, 1, 1), rating)])

        # Two held-out fixtures to evaluate: a heavy Alpha home favourite,
        # and a genuinely close Charlie-vs-Delta match.
        eval_fixture_1 = _make_fixture("Alpha", "Delta", EVAL_KICKOFF, tag="eval-1")
        eval_fixture_2 = _make_fixture(
            "Charlie", "Delta", EVAL_KICKOFF + timedelta(days=1), tag="eval-2"
        )
        fixtures_repo.add_all([eval_fixture_1, eval_fixture_2])
        results_repo.add_all(
            [
                _make_result(eval_fixture_1, 2, 0),
                _make_result(eval_fixture_2, 1, 1),
            ]
        )
        odds_repo.add_all(
            [
                _make_quote(
                    eval_fixture_1,
                    MatchWinnerSelection.HOME,
                    "1.5",
                    EVAL_KICKOFF - timedelta(hours=3),
                ),
                _make_quote(
                    eval_fixture_1,
                    MatchWinnerSelection.DRAW,
                    "4.5",
                    EVAL_KICKOFF - timedelta(hours=3),
                ),
                _make_quote(
                    eval_fixture_1,
                    MatchWinnerSelection.AWAY,
                    "6.0",
                    EVAL_KICKOFF - timedelta(hours=3),
                ),
                _make_quote(
                    eval_fixture_2,
                    MatchWinnerSelection.HOME,
                    "2.6",
                    EVAL_KICKOFF - timedelta(hours=3),
                ),
                _make_quote(
                    eval_fixture_2,
                    MatchWinnerSelection.DRAW,
                    "3.2",
                    EVAL_KICKOFF - timedelta(hours=3),
                ),
                _make_quote(
                    eval_fixture_2,
                    MatchWinnerSelection.AWAY,
                    "2.9",
                    EVAL_KICKOFF - timedelta(hours=3),
                ),
            ]
        )

        # Point-in-time views for fitting: bounded to TRAINING_AS_OF, so the
        # not-yet-played (as of that cutoff) evaluation fixtures cannot leak
        # into the training set.
        training_fixture_view = PointInTimeView(fixtures_repo, TRAINING_AS_OF)
        training_result_view = PointInTimeView(results_repo, TRAINING_AS_OF)
        # Point-in-time views for prediction time: bounded to AS_OF, after
        # both evaluation fixtures have been played and priced.
        fixture_view = PointInTimeView(fixtures_repo, AS_OF)
        rating_view = PointInTimeView(ratings_repo, AS_OF)

        training_matches = league_match_history(
            training_fixture_view, training_result_view, competition_id=COMPETITION_ID
        )
        assert len(training_matches) == len(training_scores)

        poisson_model = poisson.fit(training_matches)
        dixon_coles_params = dixon_coles.fit(training_matches, decay_reference=AS_OF, xi=0.0)

        eval_fixtures = (eval_fixture_1, eval_fixture_2)
        poisson_probabilities: dict[CanonicalId, MatchWinnerProbabilities] = {}
        dixon_coles_probabilities: dict[CanonicalId, MatchWinnerProbabilities] = {}
        bookmaker_probabilities: dict[CanonicalId, MatchWinnerProbabilities] = {}
        elo_observations: list[tuple[float, MatchWinnerSelection]] = []
        elo_diff_by_fixture: dict[CanonicalId, float] = {}

        for fixture in eval_fixtures:
            poisson_matrix = build_scoreline_matrix(
                *poisson_model.expected_goals(fixture.home_team_id, fixture.away_team_id)
            )
            poisson_probabilities[fixture.canonical_id] = MatchWinnerProbabilities(
                home=poisson_matrix.home_win_probability,
                draw=poisson_matrix.draw_probability,
                away=poisson_matrix.away_win_probability,
            )

            dc_lambda_home, dc_lambda_away = dixon_coles_params.expected_goals(
                fixture.home_team_id, fixture.away_team_id
            )
            dc_matrix = build_scoreline_matrix(
                dc_lambda_home, dc_lambda_away, rho=dixon_coles_params.rho
            )
            dixon_coles_probabilities[fixture.canonical_id] = MatchWinnerProbabilities(
                home=dc_matrix.home_win_probability,
                draw=dc_matrix.draw_probability,
                away=dc_matrix.away_win_probability,
            )

            book = bookmaker_implied_probabilities(fixture.canonical_id, odds_repo, as_of=AS_OF)
            assert book is not None
            bookmaker_probabilities[fixture.canonical_id] = book

            elo_values = elo_feature.compute(fixture_view, rating_view, fixture.canonical_id)
            assert elo_values is not None
            elo_diff = elo_values["elo_diff"]
            assert isinstance(elo_diff, float)
            elo_diff_by_fixture[fixture.canonical_id] = elo_diff

        # Fit the Elo baseline on the training window's own elo_diff ->
        # outcome relationship (using the fixed post-training ratings as a
        # stand-in, since this integration test's point is wiring, not Elo
        # dynamics), then predict for the eval fixtures.
        for (home, away), (home_goals, away_goals) in training_scores.items():
            diff = rating_by_team[home] - rating_by_team[away]
            if home_goals > away_goals:
                selection = MatchWinnerSelection.HOME
            elif home_goals < away_goals:
                selection = MatchWinnerSelection.AWAY
            else:
                selection = MatchWinnerSelection.DRAW
            elo_observations.append((diff, selection))

        elo_params = elo_baseline_model.fit(elo_observations)
        elo_probabilities = {
            fixture_id: elo_params.predict(elo_diff_by_fixture[fixture_id])
            for fixture_id in elo_diff_by_fixture
        }

        sources = {
            "poisson_v1": poisson_probabilities,
            "dixon_coles_v1": dixon_coles_probabilities,
            "bookmaker_implied": bookmaker_probabilities,
            "elo_baseline_v1": elo_probabilities,
        }

        evaluations = {
            name: evaluate_match_winner_source(
                name,
                probabilities,
                odds=odds_repo,
                results=results_repo,
                prediction_timestamp=PREDICTION_TIME,
            )
            for name, probabilities in sources.items()
        }

        for name, evaluation in evaluations.items():
            assert evaluation.fixture_count == 2, name
            assert evaluation.backtest.prediction_count == 6, name
            assert 0.0 <= evaluation.backtest.brier_score <= 2.0, name
            assert evaluation.backtest.log_loss >= 0.0, name
            assert 0.0 <= evaluation.mean_ranked_probability_score <= 1.0, name
            # Both fixtures have a full pre-signal-time book, so every
            # prediction should find a signal-time quote.
            assert evaluation.backtest.price_unavailable_count == 0, name

        # Alpha, the league's dominant home side, actually won 2-0: every
        # source with a genuine signal should have favoured Alpha over a
        # coin flip for that fixture.
        for name, probabilities in sources.items():
            assert probabilities[eval_fixture_1.canonical_id].home > 1 / 3, name

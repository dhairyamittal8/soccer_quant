"""End-to-end M8 integration test: fit the Bayesian hierarchical Poisson
model on a small league's match history (via the Feature Store's
`league_match_history` join), build Match Winner probabilities for two
held-out fixtures, and evaluate it through the same M5 backtest harness
`test_m6_evaluation_integration.py` runs Poisson, Dixon-Coles, the
bookmaker, and the Elo baseline through.

Proves this milestone's model composes with the shared evaluation pipeline
exactly like M6's models do -- `models.evaluation.evaluate_match_winner_source`
needed no change to accept it, matching `ARCHITECTURE.md` §6's requirement
that every model in this family is "evaluated primarily on calibration...
not accuracy" through one harness. A self-contained fixture set rather than
extending `test_m6_evaluation_integration.py` directly: that file belongs to
a completed milestone (`docs/ROADMAP.md`'s rule against modifying one absent
a real bug), and test modules are not importable across files in this
suite's own convention (no `__init__.py`; see `tests/conftest.py`).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.feature_store.features.league_history import league_match_history
from soccer_quant.data.feature_store.ports import PointInTimeView
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.models import bayesian
from soccer_quant.models.evaluation import evaluate_match_winner_source
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities
from soccer_quant.models.scoreline_matrix import build as build_scoreline_matrix

PROVIDER_ID = "integration-test"
COMPETITION_ID = derive_canonical_id(EntityType.COMPETITION, "M8 Integration League", "INT")
SEASON_ID = derive_canonical_id(EntityType.SEASON, COMPETITION_ID, "2025-2026")

TRAINING_START = datetime(2025, 8, 1, 15, 0, tzinfo=UTC)
EVAL_KICKOFF = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)
PREDICTION_TIME = EVAL_KICKOFF - timedelta(hours=2)
AS_OF = EVAL_KICKOFF + timedelta(days=1)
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


class TestM8EvaluationIntegration:
    def test_the_bayesian_model_evaluates_against_the_same_backtest_harness(self) -> None:
        # The same deterministic double round-robin
        # test_m6_evaluation_integration.py uses: Alpha and Bravo are the
        # league's strong sides, Charlie and Delta are weak.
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
        odds_repo = InMemoryRecordRepository[OddsQuote]()

        day = 0
        for (home, away), (home_goals, away_goals) in training_scores.items():
            kickoff = TRAINING_START + timedelta(days=day)
            fixture = _make_fixture(home, away, kickoff, tag=f"train-{day}")
            fixtures_repo.add_all([fixture])
            results_repo.add_all([_make_result(fixture, home_goals, away_goals)])
            day += 7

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

        training_fixture_view = PointInTimeView(fixtures_repo, TRAINING_AS_OF)
        training_result_view = PointInTimeView(results_repo, TRAINING_AS_OF)

        training_matches = league_match_history(
            training_fixture_view, training_result_view, competition_id=COMPETITION_ID
        )
        assert len(training_matches) == len(training_scores)

        bayesian_params = bayesian.fit(
            training_matches, draws=500, tune=500, chains=4, cores=1, random_seed=11
        )

        eval_fixtures = (eval_fixture_1, eval_fixture_2)
        bayesian_probabilities: dict[CanonicalId, MatchWinnerProbabilities] = {}

        for fixture in eval_fixtures:
            lambda_home, lambda_away = bayesian_params.expected_goals(
                fixture.home_team_id, fixture.away_team_id
            )
            matrix = build_scoreline_matrix(lambda_home, lambda_away)
            bayesian_probabilities[fixture.canonical_id] = MatchWinnerProbabilities(
                home=matrix.home_win_probability,
                draw=matrix.draw_probability,
                away=matrix.away_win_probability,
            )

        evaluation = evaluate_match_winner_source(
            "bayesian_hierarchical_poisson_v1",
            bayesian_probabilities,
            odds=odds_repo,
            results=results_repo,
            prediction_timestamp=PREDICTION_TIME,
        )

        assert evaluation.fixture_count == 2
        assert evaluation.backtest.prediction_count == 6
        assert 0.0 <= evaluation.backtest.brier_score <= 2.0
        assert evaluation.backtest.log_loss >= 0.0
        assert 0.0 <= evaluation.mean_ranked_probability_score <= 1.0
        # Both fixtures have a full pre-signal-time book, so every
        # prediction should find a signal-time quote.
        assert evaluation.backtest.price_unavailable_count == 0

        # Alpha, the league's dominant home side, actually won 2-0: the
        # model should favour Alpha over a coin flip for that fixture.
        assert bayesian_probabilities[eval_fixture_1.canonical_id].home > 1 / 3

        # expected_goals_samples composes with the same fixtures: exercised
        # here (rather than only against hand-built posteriors, as
        # test_bayesian_model.py does) to prove it works against a real
        # fitted posterior too.
        lambda_home_samples, lambda_away_samples = bayesian_params.expected_goals_samples(
            eval_fixture_1.home_team_id, eval_fixture_1.away_team_id
        )
        assert lambda_home_samples.shape == (500 * 4,)
        assert lambda_away_samples.shape == (500 * 4,)
        assert (lambda_home_samples > 0).all()

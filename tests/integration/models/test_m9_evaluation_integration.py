"""End-to-end M9 integration test: build the LightGBM training/prediction
frame from two *real* Feature Store definitions (`recent_form`,
team-scoped, and `elo_ratings`, fixture-scoped -- computed directly via
their own `compute` functions against the same Silver repositories the
other sources in this test train on, not faked), fit the LightGBM Match
Winner classifier on it, and evaluate it side by side with Poisson,
Dixon-Coles, the bookmaker's own implied probabilities, and the Elo
baseline -- the same four sources `test_m6_evaluation_integration.py`
evaluates -- through the same M5 backtest harness.

Proves `models.evaluation.evaluate_match_winner_source` needed no change
to accept LightGBM as a fifth source (`ARCHITECTURE.md` §6's "evaluated
primarily on calibration... not accuracy" requirement, exercised, not
merely asserted), and that `models.gbm.dataset.build_training_frame`
composes with real `compute` functions' output, not only the
`FakeFeatureStore` `tests/unit/models/gbm/test_dataset.py` uses to test
the join in isolation.

A self-contained fixture set rather than extending
`test_m6_evaluation_integration.py`/`test_m8_evaluation_integration.py`
directly: both belong to completed milestones (`docs/ROADMAP.md`'s rule
against modifying one absent a real bug), and test modules are not
importable across files in this suite's own convention (no `__init__.py`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.types import MatchStatus, Score, UtcDatetime
from soccer_quant.data.feature_store.features import elo as elo_feature
from soccer_quant.data.feature_store.features import recent_form as recent_form_feature
from soccer_quant.data.feature_store.features.league_history import league_match_history
from soccer_quant.data.feature_store.ports import (
    FeatureFrame,
    FeatureRow,
    FeatureValue,
    PointInTimeView,
)
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.schemas.observations import TeamRating
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.models import dixon_coles, gbm, poisson
from soccer_quant.models import elo_baseline as elo_baseline_model
from soccer_quant.models.evaluation import (
    bookmaker_implied_probabilities,
    evaluate_match_winner_source,
)
from soccer_quant.models.gbm import FeatureSource
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities
from soccer_quant.models.scoreline_matrix import build as build_scoreline_matrix

PROVIDER_ID = "integration-test"
COMPETITION_ID = derive_canonical_id(EntityType.COMPETITION, "M9 Integration League", "INT")
SEASON_ID = derive_canonical_id(EntityType.SEASON, COMPETITION_ID, "2025-2026")

TRAINING_START = datetime(2025, 8, 1, 15, 0, tzinfo=UTC)
EVAL_KICKOFF = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)
PREDICTION_TIME = EVAL_KICKOFF - timedelta(hours=2)
AS_OF = EVAL_KICKOFF + timedelta(days=1)
TRAINING_AS_OF = TRAINING_START + timedelta(days=90)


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


class _StaticFeatureStore:
    """A `FeatureStore` serving one pre-computed `FeatureFrame`, filtered to
    whichever `entity_ids` are asked for.

    `models.gbm.dataset.build_training_frame` needs a `FeatureStore`
    (`get_features(entity_ids, as_of) -> FeatureFrame`), not a bare
    `compute` function -- this is the thin adapter between the two, built
    once per real feature set below from that feature set's own `compute`,
    so LightGBM trains on genuinely computed feature values rather than
    hand-faked ones. `as_of` is accepted and ignored: the frame it serves
    was already computed at a fixed cutoff by `_compute_frame`, the same
    "cutoff already applied upstream" shape `FakeFeatureStore` in
    `tests/unit/models/gbm/conftest.py` uses for the same reason.
    """

    def __init__(self, frame: FeatureFrame) -> None:
        self._frame = frame

    def get_features(self, entity_ids: Sequence[CanonicalId], as_of: UtcDatetime) -> FeatureFrame:
        wanted = set(entity_ids)
        rows = tuple(row for row in self._frame.rows if row.entity_id in wanted)
        return FeatureFrame(
            feature_set=self._frame.feature_set,
            feature_set_version=self._frame.feature_set_version,
            as_of=as_of,
            rows=rows,
        )


type _ComputeFn = Callable[
    [PointInTimeView[Any], PointInTimeView[Any], CanonicalId], Mapping[str, FeatureValue] | None
]
"""The shape every M4.5/M5/M7 feature module's own `compute` function
shares: two point-in-time views plus one entity id in, this entity's
feature values (or `None`, nothing computable) out. The two view types
differ per feature module (`recent_form.compute` reads `Fixture` and
`MatchResult`; `elo.compute` reads `Fixture` and `TeamRating`), so `Any`
stands in for whichever pair a given call site actually supplies."""


def _compute_frame(
    name: str,
    version: str,
    compute: _ComputeFn,
    view_a: PointInTimeView[Any],
    view_b: PointInTimeView[Any],
    entity_ids: Sequence[CanonicalId],
    as_of: UtcDatetime,
) -> FeatureFrame:
    """Build a `FeatureFrame` by calling a feature module's own `compute`
    once per entity -- what `data.feature_store.features.build
    .assemble_feature_frame` does internally, reproduced narrowly here so
    this test does not also need a `FeatureDefinitionRepository` just to
    get a `FeatureFrame` out of an already-tested `compute` function.
    """
    rows = []
    for entity_id in entity_ids:
        values = compute(view_a, view_b, entity_id)
        if values is not None:
            rows.append(FeatureRow(entity_id=entity_id, values=values))
    return FeatureFrame(
        feature_set=name, feature_set_version=version, as_of=as_of, rows=tuple(rows)
    )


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


class TestM9EvaluationIntegration:
    def test_lightgbm_evaluates_alongside_poisson_dixon_coles_bookmaker_and_elo(self) -> None:
        # The same deterministic double round-robin
        # test_m6_evaluation_integration.py uses: Alpha and Bravo are the
        # league's strong sides, Charlie and Delta are weak. Repeated
        # across three "seasons" (distinct kickoffs, identical results) so
        # LightGBM's training set is more than the 12 rows one round-robin
        # gives it -- enough for its per-leaf minimum to actually split on
        # the real recent_form/elo_ratings signal below.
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
        training_fixture_ids: list[CanonicalId] = []
        for repeat in range(3):
            for (home, away), (home_goals, away_goals) in training_scores.items():
                kickoff = TRAINING_START + timedelta(days=day)
                fixture = _make_fixture(home, away, kickoff, tag=f"train-{repeat}-{day}")
                fixtures_repo.add_all([fixture])
                results_repo.add_all([_make_result(fixture, home_goals, away_goals)])
                training_fixture_ids.append(fixture.canonical_id)
                day += 2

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
        training_rating_view = PointInTimeView(ratings_repo, TRAINING_AS_OF)

        training_matches = league_match_history(
            training_fixture_view, training_result_view, competition_id=COMPETITION_ID
        )
        assert len(training_matches) == len(training_scores) * 3

        poisson_model = poisson.fit(training_matches)
        dixon_coles_params = dixon_coles.fit(training_matches, decay_reference=AS_OF, xi=0.0)

        eval_fixtures = (eval_fixture_1, eval_fixture_2)
        eval_fixture_ids = [f.canonical_id for f in eval_fixtures]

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

        # --- LightGBM: real recent_form (team-scoped) and elo_ratings
        # (fixture-scoped) feature values, computed directly via each
        # module's own `compute`, wrapped in the thin _StaticFeatureStore
        # adapter build_training_frame needs.
        team_ids = [_team_id(name) for name in ("Alpha", "Bravo", "Charlie", "Delta")]

        training_recent_form_frame = _compute_frame(
            recent_form_feature.NAME,
            recent_form_feature.VERSION,
            recent_form_feature.compute,
            training_fixture_view,
            training_result_view,
            team_ids,
            TRAINING_AS_OF,
        )
        training_elo_frame = _compute_frame(
            elo_feature.NAME,
            elo_feature.VERSION,
            elo_feature.compute,
            training_fixture_view,
            training_rating_view,
            training_fixture_ids,
            TRAINING_AS_OF,
        )
        eval_recent_form_frame = _compute_frame(
            recent_form_feature.NAME,
            recent_form_feature.VERSION,
            recent_form_feature.compute,
            fixture_view,
            PointInTimeView(results_repo, AS_OF),
            team_ids,
            AS_OF,
        )
        eval_elo_frame = _compute_frame(
            elo_feature.NAME,
            elo_feature.VERSION,
            elo_feature.compute,
            fixture_view,
            rating_view,
            eval_fixture_ids,
            AS_OF,
        )

        training_team_sources = [
            FeatureSource(
                definition=recent_form_feature.DEFINITION,
                store=_StaticFeatureStore(training_recent_form_frame),
            )
        ]
        training_fixture_sources = [
            FeatureSource(
                definition=elo_feature.DEFINITION, store=_StaticFeatureStore(training_elo_frame)
            )
        ]
        eval_team_sources = [
            FeatureSource(
                definition=recent_form_feature.DEFINITION,
                store=_StaticFeatureStore(eval_recent_form_frame),
            )
        ]
        eval_fixture_sources = [
            FeatureSource(
                definition=elo_feature.DEFINITION, store=_StaticFeatureStore(eval_elo_frame)
            )
        ]

        training_frame = gbm.build_training_frame(
            training_fixture_ids,
            fixtures=fixtures_repo,
            results=results_repo,
            team_feature_sources=training_team_sources,
            fixture_feature_sources=training_fixture_sources,
            as_of=TRAINING_AS_OF,
        )
        assert all(row.label is not None for row in training_frame.rows)

        lightgbm_model = gbm.fit(training_frame, min_data_in_leaf=5, seed=11)

        prediction_frame = gbm.build_training_frame(
            eval_fixture_ids,
            fixtures=fixtures_repo,
            results=None,
            team_feature_sources=eval_team_sources,
            fixture_feature_sources=eval_fixture_sources,
            as_of=AS_OF,
        )
        assert len(prediction_frame.rows) == 2

        lightgbm_probabilities = {
            row.fixture_id: lightgbm_model.predict(row.features) for row in prediction_frame.rows
        }

        sources = {
            "poisson_v1": poisson_probabilities,
            "dixon_coles_v1": dixon_coles_probabilities,
            "bookmaker_implied": bookmaker_probabilities,
            "elo_baseline_v1": elo_probabilities,
            "lightgbm_v1": lightgbm_probabilities,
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
            # The calibration curve this milestone's own diagnostics rest
            # on -- a real, non-empty binned reliability table, not merely
            # present as a field.
            assert len(evaluation.backtest.calibration_curve) > 0, name

        # Alpha, the league's dominant home side, actually won 2-0: every
        # source with a genuine signal -- LightGBM included -- should have
        # favoured Alpha over a coin flip for that fixture.
        for name, probabilities in sources.items():
            assert probabilities[eval_fixture_1.canonical_id].home > 1 / 3, name

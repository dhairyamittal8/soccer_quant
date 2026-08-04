"""End-to-end M10 integration test: fit the Elo baseline, Dixon-Coles, the
Bayesian hierarchical Poisson model, and LightGBM on a training window,
compute their probabilities for a second, held-out window to fit the
stacking ensemble on, then evaluate the fitted ensemble -- alongside all
four individual sources, per M9's own "compare against existing sources"
precedent -- against a third, further held-out window, all through the
unchanged M5 backtest harness.

Three windows, not two, is the one genuine addition this test makes over
`test_m6_evaluation_integration.py`/`test_m8_evaluation_integration.py`/
`test_m9_evaluation_integration.py`'s own train/eval split: the ensemble
is itself a fitted model (`models.ensemble.model.fit`), and its own
docstring is explicit about what "held-out" means for it -- "fixtures none
of the four base models were themselves fit or trained on". A two-window
split would let the ensemble's stacking weights fit against the same
fixtures the base models memorized, overstating how well the combination
generalizes; the same shape of leakage this platform is deliberately
careful about everywhere else (point-in-time correctness, signal-time
odds, M9's own `referee_form` exclusion). The three windows:

1. **Training** -- the four base models are fit here, and only here.
2. **Ensemble-fit** -- the base models' (already-fixed) predictions for
   these fixtures, paired with the actual outcomes, are what
   `ensemble.fit` learns its stacking weights from.
3. **Evaluation** -- two held-out fixtures, evaluated through
   `models.evaluation.evaluate_match_winner_source` exactly as
   M6/M8/M9's own integration tests do.

A self-contained fixture set rather than extending any of the three prior
integration tests directly: all belong to completed milestones
(`docs/ROADMAP.md`'s rule against modifying one absent a real bug), and
test modules are not importable across files in this suite's own
convention (no `__init__.py`).
"""

from __future__ import annotations

import math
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
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.models import bayesian, dixon_coles, ensemble, gbm
from soccer_quant.models import elo_baseline as elo_baseline_model
from soccer_quant.models.ensemble import EnsembleObservation
from soccer_quant.models.evaluation import evaluate_match_winner_source
from soccer_quant.models.gbm import FeatureSource
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities
from soccer_quant.models.scoreline_matrix import build as build_scoreline_matrix

PROVIDER_ID = "integration-test"
COMPETITION_ID = derive_canonical_id(EntityType.COMPETITION, "M10 Integration League", "INT")
SEASON_ID = derive_canonical_id(EntityType.SEASON, COMPETITION_ID, "2025-2026")

TRAINING_START = datetime(2025, 8, 1, 15, 0, tzinfo=UTC)
TRAINING_AS_OF = TRAINING_START + timedelta(days=90)

ENSEMBLE_FIT_START = TRAINING_START + timedelta(days=120)
ENSEMBLE_FIT_AS_OF = ENSEMBLE_FIT_START + timedelta(days=40)

EVAL_KICKOFF = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)
PREDICTION_TIME = EVAL_KICKOFF - timedelta(hours=2)
AS_OF = EVAL_KICKOFF + timedelta(days=1)

# Elo and Bayesian source names match the convention every prior
# milestone's own evaluation-integration test uses.
ELO_SOURCE = "elo_baseline_v1"
DIXON_COLES_SOURCE = "dixon_coles_v1"
BAYESIAN_SOURCE = "bayesian_hierarchical_poisson_v1"
LIGHTGBM_SOURCE = "lightgbm_v1"
ENSEMBLE_SOURCE = "ensemble_v1"

TEAM_NAMES = ("Alpha", "Bravo", "Charlie", "Delta")

# Alpha and Bravo are the league's strong sides; Charlie and Delta are
# weak -- the same shape of double round-robin every prior milestone's own
# integration test encodes.
ROUND_ROBIN_SCORES: dict[tuple[str, str], tuple[int, int]] = {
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

RATING_BY_TEAM = {"Alpha": 1650.0, "Bravo": 1600.0, "Charlie": 1480.0, "Delta": 1450.0}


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
    whichever `entity_ids` are asked for -- the adapter
    `models.gbm.dataset.build_training_frame` needs between a bare
    `compute` function and its own `FeatureStore` contract. Matches
    `test_m9_evaluation_integration.py`'s identically-named, identically-
    shaped local fake; not shared across files per this suite's own
    convention.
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
    once per entity -- see `test_m9_evaluation_integration.py`'s identical
    helper for the full rationale (this test does not need a
    `FeatureDefinitionRepository` just to get a `FeatureFrame` out of an
    already-tested `compute` function).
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


def _round_robin_fixtures(
    fixtures_repo: RecordRepository[Fixture],
    results_repo: RecordRepository[MatchResult],
    *,
    start: datetime,
    repeats: int,
    tag_prefix: str,
) -> list[CanonicalId]:
    """Add `repeats` copies of `ROUND_ROBIN_SCORES` as fixtures/results,
    two days apart, starting at `start`. Returns the fixture ids in
    kickoff order."""
    fixture_ids = []
    day = 0
    for repeat in range(repeats):
        for (home, away), (home_goals, away_goals) in ROUND_ROBIN_SCORES.items():
            kickoff = start + timedelta(days=day)
            fixture = _make_fixture(home, away, kickoff, tag=f"{tag_prefix}-{repeat}-{day}")
            fixtures_repo.add_all([fixture])
            results_repo.add_all([_make_result(fixture, home_goals, away_goals)])
            fixture_ids.append(fixture.canonical_id)
            day += 2
    return fixture_ids


def _lightgbm_probabilities(
    fixture_ids: Sequence[CanonicalId],
    *,
    fixtures_repo: RecordRepository[Fixture],
    results_repo: RecordRepository[MatchResult],
    ratings_repo: RecordRepository[TeamRating],
    model: gbm.LightGBMMatchWinnerModel,
    as_of: UtcDatetime,
) -> dict[CanonicalId, MatchWinnerProbabilities]:
    """LightGBM's Match Winner probabilities for `fixture_ids`, built from
    the same two real feature sets (`recent_form`, `elo_ratings`) the
    model was trained on, at `as_of`.

    `results_repo` is the real Silver match-result repository, not a
    throwaway -- `recent_form.compute` needs every team's actual prior
    results to compute its form, and passing an empty stand-in would
    silently degrade the feature to NaN for every team, exactly the gap
    `test_m9_evaluation_integration.py`'s own `elo_ratings` source fell
    into (a rating dated after its cutoff, invisible when it should have
    been real) -- not repeated here.
    """
    fixture_view = PointInTimeView(fixtures_repo, as_of)
    rating_view = PointInTimeView(ratings_repo, as_of)
    result_view = PointInTimeView(results_repo, as_of)
    team_ids = [_team_id(name) for name in TEAM_NAMES]

    recent_form_frame = _compute_frame(
        recent_form_feature.NAME,
        recent_form_feature.VERSION,
        recent_form_feature.compute,
        fixture_view,
        result_view,
        team_ids,
        as_of,
    )
    elo_frame = _compute_frame(
        elo_feature.NAME,
        elo_feature.VERSION,
        elo_feature.compute,
        fixture_view,
        rating_view,
        fixture_ids,
        as_of,
    )
    prediction_frame = gbm.build_training_frame(
        fixture_ids,
        fixtures=fixtures_repo,
        results=None,
        team_feature_sources=[
            FeatureSource(
                definition=recent_form_feature.DEFINITION,
                store=_StaticFeatureStore(recent_form_frame),
            )
        ],
        fixture_feature_sources=[
            FeatureSource(definition=elo_feature.DEFINITION, store=_StaticFeatureStore(elo_frame))
        ],
        as_of=as_of,
    )
    return {row.fixture_id: model.predict(row.features) for row in prediction_frame.rows}


class TestM10EvaluationIntegration:
    def test_ensemble_evaluates_alongside_its_four_base_sources(self) -> None:
        fixtures_repo = InMemoryRecordRepository[Fixture]()
        results_repo = InMemoryRecordRepository[MatchResult]()
        ratings_repo = InMemoryRecordRepository[TeamRating]()
        odds_repo = InMemoryRecordRepository[OddsQuote]()

        # Rated well before every cutoff below, so both elo_baseline's own
        # elo_diff input and LightGBM's elo_ratings feature source see it
        # at every stage -- a rating dated after a cutoff would silently
        # resolve to NaN/nothing-computable there instead, understating
        # what LightGBM is actually trained on.
        for team, rating in RATING_BY_TEAM.items():
            ratings_repo.add_all([_make_rating(team, date(2025, 7, 15), rating)])

        # --- Window 1: training. The four base models are fit here and
        # only here.
        training_fixture_ids = _round_robin_fixtures(
            fixtures_repo, results_repo, start=TRAINING_START, repeats=3, tag_prefix="train"
        )
        training_fixture_view = PointInTimeView(fixtures_repo, TRAINING_AS_OF)
        training_result_view = PointInTimeView(results_repo, TRAINING_AS_OF)

        training_matches = league_match_history(
            training_fixture_view, training_result_view, competition_id=COMPETITION_ID
        )
        assert len(training_matches) == len(training_fixture_ids)

        dixon_coles_params = dixon_coles.fit(
            training_matches, decay_reference=TRAINING_AS_OF, xi=0.0
        )
        bayesian_posterior = bayesian.fit(
            training_matches, draws=500, tune=500, chains=4, cores=1, random_seed=11
        )

        elo_observations: list[tuple[float, MatchWinnerSelection]] = []
        for (home, away), (home_goals, away_goals) in ROUND_ROBIN_SCORES.items():
            diff = RATING_BY_TEAM[home] - RATING_BY_TEAM[away]
            if home_goals > away_goals:
                selection = MatchWinnerSelection.HOME
            elif home_goals < away_goals:
                selection = MatchWinnerSelection.AWAY
            else:
                selection = MatchWinnerSelection.DRAW
            elo_observations.append((diff, selection))
        elo_params = elo_baseline_model.fit(elo_observations)

        training_team_ids = [_team_id(name) for name in TEAM_NAMES]
        training_recent_form_frame = _compute_frame(
            recent_form_feature.NAME,
            recent_form_feature.VERSION,
            recent_form_feature.compute,
            training_fixture_view,
            training_result_view,
            training_team_ids,
            TRAINING_AS_OF,
        )
        training_elo_frame = _compute_frame(
            elo_feature.NAME,
            elo_feature.VERSION,
            elo_feature.compute,
            training_fixture_view,
            PointInTimeView(ratings_repo, TRAINING_AS_OF),
            training_fixture_ids,
            TRAINING_AS_OF,
        )
        lightgbm_training_frame = gbm.build_training_frame(
            training_fixture_ids,
            fixtures=fixtures_repo,
            results=results_repo,
            team_feature_sources=[
                FeatureSource(
                    definition=recent_form_feature.DEFINITION,
                    store=_StaticFeatureStore(training_recent_form_frame),
                )
            ],
            fixture_feature_sources=[
                FeatureSource(
                    definition=elo_feature.DEFINITION,
                    store=_StaticFeatureStore(training_elo_frame),
                )
            ],
            as_of=TRAINING_AS_OF,
        )
        assert all(row.label is not None for row in lightgbm_training_frame.rows)
        # Both real feature sets must actually be populated by the last
        # training round, not silently NaN throughout -- the exact gap
        # test_m9_evaluation_integration.py's own elo_ratings source fell
        # into when its rating was dated after the cutoff that mattered.
        last_row = lightgbm_training_frame.rows[-1]
        assert not math.isnan(last_row.features["home_team_form_points_last5"])
        assert not math.isnan(last_row.features["elo_diff"])
        lightgbm_model = gbm.fit(lightgbm_training_frame, min_data_in_leaf=5, seed=11)

        # --- Window 2: ensemble-fit. None of the four base models above
        # were trained on these fixtures; their (already-fixed)
        # predictions for them, paired with the actual outcomes, are what
        # the ensemble learns its stacking weights from.
        ensemble_fit_fixture_ids = _round_robin_fixtures(
            fixtures_repo,
            results_repo,
            start=ENSEMBLE_FIT_START,
            repeats=1,
            tag_prefix="ensemble-fit",
        )
        ensemble_fit_fixtures = {
            fid: fixtures_repo.require(fid, known_at=ENSEMBLE_FIT_AS_OF)
            for fid in ensemble_fit_fixture_ids
        }

        lightgbm_ensemble_fit_probabilities = _lightgbm_probabilities(
            ensemble_fit_fixture_ids,
            fixtures_repo=fixtures_repo,
            results_repo=results_repo,
            ratings_repo=ratings_repo,
            model=lightgbm_model,
            as_of=ENSEMBLE_FIT_AS_OF,
        )

        ensemble_observations: list[EnsembleObservation] = []
        for fixture_id in ensemble_fit_fixture_ids:
            fixture = ensemble_fit_fixtures[fixture_id]
            result = results_repo.require(
                derive_canonical_id(EntityType.MATCH_RESULT, fixture_id),
                known_at=ENSEMBLE_FIT_AS_OF,
            )
            margin = result.full_time.goal_margin
            actual = (
                MatchWinnerSelection.HOME
                if margin > 0
                else MatchWinnerSelection.AWAY if margin < 0 else MatchWinnerSelection.DRAW
            )

            dc_lambda_home, dc_lambda_away = dixon_coles_params.expected_goals(
                fixture.home_team_id, fixture.away_team_id
            )
            dc_matrix = build_scoreline_matrix(
                dc_lambda_home, dc_lambda_away, rho=dixon_coles_params.rho
            )
            dixon_coles_probabilities = MatchWinnerProbabilities(
                home=dc_matrix.home_win_probability,
                draw=dc_matrix.draw_probability,
                away=dc_matrix.away_win_probability,
            )

            bayesian_lambda_home, bayesian_lambda_away = bayesian_posterior.expected_goals(
                fixture.home_team_id, fixture.away_team_id
            )
            bayesian_matrix = build_scoreline_matrix(bayesian_lambda_home, bayesian_lambda_away)
            bayesian_probabilities = MatchWinnerProbabilities(
                home=bayesian_matrix.home_win_probability,
                draw=bayesian_matrix.draw_probability,
                away=bayesian_matrix.away_win_probability,
            )

            elo_diff = (
                RATING_BY_TEAM[
                    next(name for name in TEAM_NAMES if _team_id(name) == fixture.home_team_id)
                ]
                - RATING_BY_TEAM[
                    next(name for name in TEAM_NAMES if _team_id(name) == fixture.away_team_id)
                ]
            )
            elo_probabilities = elo_params.predict(elo_diff)

            ensemble_observations.append(
                EnsembleObservation(
                    by_source={
                        ELO_SOURCE: elo_probabilities,
                        DIXON_COLES_SOURCE: dixon_coles_probabilities,
                        BAYESIAN_SOURCE: bayesian_probabilities,
                        LIGHTGBM_SOURCE: lightgbm_ensemble_fit_probabilities[fixture_id],
                    },
                    actual=actual,
                )
            )

        ensemble_params = ensemble.fit(ensemble_observations)
        assert set(ensemble_params.source_names) == {
            ELO_SOURCE,
            DIXON_COLES_SOURCE,
            BAYESIAN_SOURCE,
            LIGHTGBM_SOURCE,
        }

        # --- Window 3: evaluation. Two held-out fixtures, evaluated
        # through the same M5 backtest harness M6/M8/M9 already use.
        eval_fixture_1 = _make_fixture("Alpha", "Delta", EVAL_KICKOFF, tag="eval-1")
        eval_fixture_2 = _make_fixture(
            "Charlie", "Delta", EVAL_KICKOFF + timedelta(days=1), tag="eval-2"
        )
        fixtures_repo.add_all([eval_fixture_1, eval_fixture_2])
        results_repo.add_all(
            [_make_result(eval_fixture_1, 2, 0), _make_result(eval_fixture_2, 1, 1)]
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

        eval_fixtures = (eval_fixture_1, eval_fixture_2)
        lightgbm_eval_probabilities = _lightgbm_probabilities(
            [f.canonical_id for f in eval_fixtures],
            fixtures_repo=fixtures_repo,
            results_repo=results_repo,
            ratings_repo=ratings_repo,
            model=lightgbm_model,
            as_of=AS_OF,
        )

        dixon_coles_probabilities_by_fixture: dict[CanonicalId, MatchWinnerProbabilities] = {}
        bayesian_probabilities_by_fixture: dict[CanonicalId, MatchWinnerProbabilities] = {}
        elo_probabilities_by_fixture: dict[CanonicalId, MatchWinnerProbabilities] = {}
        ensemble_probabilities_by_fixture: dict[CanonicalId, MatchWinnerProbabilities] = {}

        for fixture in eval_fixtures:
            dc_lambda_home, dc_lambda_away = dixon_coles_params.expected_goals(
                fixture.home_team_id, fixture.away_team_id
            )
            dc_matrix = build_scoreline_matrix(
                dc_lambda_home, dc_lambda_away, rho=dixon_coles_params.rho
            )
            dixon_coles_probabilities_by_fixture[fixture.canonical_id] = MatchWinnerProbabilities(
                home=dc_matrix.home_win_probability,
                draw=dc_matrix.draw_probability,
                away=dc_matrix.away_win_probability,
            )

            bayesian_lambda_home, bayesian_lambda_away = bayesian_posterior.expected_goals(
                fixture.home_team_id, fixture.away_team_id
            )
            bayesian_matrix = build_scoreline_matrix(bayesian_lambda_home, bayesian_lambda_away)
            bayesian_probabilities_by_fixture[fixture.canonical_id] = MatchWinnerProbabilities(
                home=bayesian_matrix.home_win_probability,
                draw=bayesian_matrix.draw_probability,
                away=bayesian_matrix.away_win_probability,
            )

            home_name = next(name for name in TEAM_NAMES if _team_id(name) == fixture.home_team_id)
            away_name = next(name for name in TEAM_NAMES if _team_id(name) == fixture.away_team_id)
            elo_diff = RATING_BY_TEAM[home_name] - RATING_BY_TEAM[away_name]
            elo_probabilities_by_fixture[fixture.canonical_id] = elo_params.predict(elo_diff)

            ensemble_probabilities_by_fixture[fixture.canonical_id] = ensemble_params.predict(
                {
                    ELO_SOURCE: elo_probabilities_by_fixture[fixture.canonical_id],
                    DIXON_COLES_SOURCE: dixon_coles_probabilities_by_fixture[fixture.canonical_id],
                    BAYESIAN_SOURCE: bayesian_probabilities_by_fixture[fixture.canonical_id],
                    LIGHTGBM_SOURCE: lightgbm_eval_probabilities[fixture.canonical_id],
                }
            )

        sources = {
            ELO_SOURCE: elo_probabilities_by_fixture,
            DIXON_COLES_SOURCE: dixon_coles_probabilities_by_fixture,
            BAYESIAN_SOURCE: bayesian_probabilities_by_fixture,
            LIGHTGBM_SOURCE: lightgbm_eval_probabilities,
            ENSEMBLE_SOURCE: ensemble_probabilities_by_fixture,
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
            assert evaluation.backtest.price_unavailable_count == 0, name
            assert len(evaluation.backtest.calibration_curve) > 0, name

        # Alpha, the league's dominant home side, actually won 2-0: every
        # source -- the ensemble included -- should favour Alpha over a
        # coin flip.
        for name, probabilities in sources.items():
            assert probabilities[eval_fixture_1.canonical_id].home > 1 / 3, name

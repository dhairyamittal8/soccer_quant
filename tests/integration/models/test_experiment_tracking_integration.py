"""Integration test for M13 commit 3: `models.tracking.track_training_run`
wired around a *real* `gbm.fit` call and a real
`models.evaluation.evaluate_match_winner_source` call -- not a stand-in for
either, proving the reuse `docs/ROADMAP.md`'s M13 commit 3 scope requires
("wire the existing training and evaluation pipeline into the
ExperimentTracker... reuse the existing fit/evaluation flow rather than
creating a parallel training pipeline").

A hand-built `TrainingFrame` (the same minimal-signal shape
`tests/unit/models/gbm/test_model.py`'s own determinism test uses) rather
than the full Feature Store composition `test_m9_evaluation_integration.py`
exercises: that join is already proven there, and is not what this test is
about -- this test is about `track_training_run` recording the real
`ExperimentRun` a real fit + evaluate produces.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import DomainError, ExperimentRunError, ImmutabilityError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.models import gbm
from soccer_quant.models.evaluation import evaluate_match_winner_source
from soccer_quant.models.tracking import track_training_run

PROVIDER_ID = "integration-test"
EVAL_KICKOFF = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)
PREDICTION_TIME = EVAL_KICKOFF - timedelta(hours=2)

_FIT_KWARGS = {"num_boost_round": 30, "num_leaves": 7, "min_data_in_leaf": 3}
"""Same small-sample settings `tests/unit/models/gbm/test_model.py` uses --
LightGBM's own default `min_data_in_leaf=20` refuses to split at all on a
frame this small."""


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


class InMemoryExperimentTracker:
    """A minimal `ExperimentTracker` fake, matching the same shape every
    other test suite in this repository defines locally."""

    def __init__(self) -> None:
        self._runs: dict[str, ExperimentRun] = {}

    def record(self, run: ExperimentRun) -> None:
        existing = self._runs.get(run.run_id)
        if existing is not None and existing != run:
            raise ImmutabilityError(
                f"experiment run {run.run_id!r} is already recorded with different "
                "contents; a run identifier must never be reused"
            )
        self._runs[run.run_id] = run

    def get(self, run_id: str) -> ExperimentRun | None:
        return self._runs.get(run_id)

    def require(self, run_id: str) -> ExperimentRun:
        run = self._runs.get(run_id)
        if run is None:
            raise ExperimentRunError(f"no experiment run recorded as {run_id!r}")
        return run

    def iter_runs(self, *, model_family: str | None = None) -> Iterator[ExperimentRun]:
        selected = [
            run
            for run in self._runs.values()
            if model_family is None or run.model_family == model_family
        ]
        yield from sorted(selected, key=lambda run: run.started_at)


def _fixture_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.FIXTURE, name)


def _training_frame() -> gbm.TrainingFrame:
    rows = [
        gbm.TrainingRow(
            fixture_id=_fixture_id(f"train-{i}"),
            features={"a": float(i % 5) - 2.0},
            label=(
                MatchWinnerSelection.HOME
                if i % 5 >= 3
                else MatchWinnerSelection.AWAY if i % 5 <= 1 else MatchWinnerSelection.DRAW
            ),
        )
        for i in range(30)
    ]
    return gbm.TrainingFrame(as_of=EVAL_KICKOFF, feature_names=("a",), rows=tuple(rows))


def _make_result(fixture_id: CanonicalId, home_goals: int, away_goals: int) -> MatchResult:
    return MatchResult(
        fixture_id=fixture_id,
        kickoff_utc=EVAL_KICKOFF,
        full_time=Score(home=home_goals, away=away_goals),
        status=MatchStatus.FINISHED,
        ingested_at=EVAL_KICKOFF + timedelta(hours=2),
        sources=(
            SourceRef(
                provider_id=PROVIDER_ID,
                provider_native_id=str(fixture_id),
                retrieved_at=EVAL_KICKOFF + timedelta(hours=2),
            ),
        ),
    )


def _make_quote(fixture_id: CanonicalId, selection: MatchWinnerSelection, price: str) -> OddsQuote:
    observed_at = PREDICTION_TIME - timedelta(minutes=10)
    return OddsQuote(
        fixture_id=fixture_id,
        bookmaker="IntegrationBook",
        runner=MatchWinnerRunner(selection=selection),
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=observed_at,
        ingested_at=observed_at,
        sources=(
            SourceRef(
                provider_id=PROVIDER_ID,
                provider_native_id=f"{fixture_id}-{selection.value}",
                retrieved_at=observed_at,
            ),
        ),
    )


class TestExperimentTrackingWrapsRealGbmFitAndEvaluation:
    def test_a_real_fit_and_evaluation_produces_a_completed_run_with_its_metrics(
        self,
    ) -> None:
        tracker = InMemoryExperimentTracker()
        odds: RecordRepository[OddsQuote] = InMemoryRecordRepository[OddsQuote]()
        results: RecordRepository[MatchResult] = InMemoryRecordRepository[MatchResult]()

        eval_fixture = _fixture_id("eval-1")
        results.add_all([_make_result(eval_fixture, 2, 0)])
        odds.add_all(
            [
                _make_quote(eval_fixture, MatchWinnerSelection.HOME, "1.5"),
                _make_quote(eval_fixture, MatchWinnerSelection.DRAW, "4.0"),
                _make_quote(eval_fixture, MatchWinnerSelection.AWAY, "6.0"),
            ]
        )

        def _train_and_evaluate() -> dict[str, float]:
            model = gbm.fit(_training_frame(), seed=7, **_FIT_KWARGS)
            probabilities = model.predict({"a": 1.5})
            evaluation = evaluate_match_winner_source(
                "lightgbm_match_winner",
                {eval_fixture: probabilities},
                odds=odds,
                results=results,
                prediction_timestamp=PREDICTION_TIME,
            )
            return {
                "brier_score": evaluation.backtest.brier_score,
                "log_loss": evaluation.backtest.log_loss,
                "mean_ranked_probability_score": evaluation.mean_ranked_probability_score,
            }

        run = track_training_run(
            tracker,
            run_id="lightgbm-run-1",
            model_family="lightgbm_match_winner",
            dataset_version_id="gold-2026-08-02",
            feature_set_version="v1",
            train_and_evaluate=_train_and_evaluate,
            config={**_FIT_KWARGS},
            random_seed=7,
        )

        recorded = tracker.require("lightgbm-run-1")
        assert recorded is run
        assert recorded.status is ExperimentStatus.COMPLETED
        assert recorded.model_family == "lightgbm_match_winner"
        assert recorded.dataset_version_id == "gold-2026-08-02"
        assert recorded.feature_set_version == "v1"
        assert recorded.config == _FIT_KWARGS
        assert recorded.random_seed == 7
        assert recorded.finished_at >= recorded.started_at
        # The real evaluation's real metrics -- not stand-ins.
        assert 0.0 <= recorded.metrics["brier_score"] <= 2.0
        assert recorded.metrics["log_loss"] >= 0.0
        assert 0.0 <= recorded.metrics["mean_ranked_probability_score"] <= 1.0

    def test_a_fit_that_raises_on_empty_data_is_recorded_as_failed(self) -> None:
        tracker = InMemoryExperimentTracker()
        empty_frame = gbm.TrainingFrame(as_of=EVAL_KICKOFF, feature_names=("a",), rows=())

        def _train_and_evaluate() -> dict[str, float]:
            gbm.fit(empty_frame, **_FIT_KWARGS)
            raise AssertionError("unreachable -- fit() must raise on an empty frame first")

        with pytest.raises(DomainError, match="no labelled rows"):
            track_training_run(
                tracker,
                run_id="lightgbm-run-failed",
                model_family="lightgbm_match_winner",
                dataset_version_id="gold-2026-08-02",
                feature_set_version="v1",
                train_and_evaluate=_train_and_evaluate,
            )

        recorded = tracker.require("lightgbm-run-failed")
        assert recorded.status is ExperimentStatus.FAILED
        assert recorded.metrics == {}

"""Integration test for M13 commit 4: the whole chain, with no stand-ins
for any link in it.

A real `gbm.fit` + real `evaluate_match_winner_source` (commit 3's
`track_training_run`) produces a real `ExperimentRun`; that run is promoted
into a real `ModelRegistryEntry` (commit 4); and the resulting
`model_version` is then used to build an actual
`core.predictions.Prediction`, which is what "a stable model_version
suitable for `Prediction.model_version`" has to mean to be worth
anything. Finally the lineage is walked back the way a reproducibility
audit would: Prediction -> registry -> experiment run -> the
dataset_version_id, config, and seed that produced it
(`docs/ARCHITECTURE.md` §8.8).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import DomainError, ExperimentRunError, ImmutabilityError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.models import gbm
from soccer_quant.models.evaluation import evaluate_match_winner_source
from soccer_quant.models.tracking import track_training_run
from soccer_quant.registry.ports import ModelRegistryEntry
from soccer_quant.registry.promotion import promote_run_id

PROVIDER_ID = "integration-test"
EVAL_KICKOFF = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)
PREDICTION_TIME = EVAL_KICKOFF - timedelta(hours=2)
REGISTERED_AT = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)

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


class InMemoryModelRegistry:
    """A minimal `ModelRegistry` fake, matching the same shape every other
    test suite in this repository defines locally."""

    def __init__(self) -> None:
        self._entries: dict[str, ModelRegistryEntry] = {}

    def register(self, entry: ModelRegistryEntry) -> None:
        existing = self._entries.get(entry.model_version)
        if existing is not None and existing != entry:
            raise ImmutabilityError(
                f"model_version {entry.model_version!r} is already registered with "
                "different contents; a model_version must never be reused"
            )
        self._entries[entry.model_version] = entry

    def get(self, model_version: str) -> ModelRegistryEntry | None:
        return self._entries.get(model_version)

    def require(self, model_version: str) -> ModelRegistryEntry:
        entry = self._entries.get(model_version)
        if entry is None:
            raise DomainError(f"no model registered as {model_version!r}")
        return entry

    def latest(self, model_family: str) -> ModelRegistryEntry | None:
        candidates = [
            entry for entry in self._entries.values() if entry.model_family == model_family
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda entry: entry.registered_at)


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
    when = EVAL_KICKOFF + timedelta(hours=2)
    return MatchResult(
        fixture_id=fixture_id,
        kickoff_utc=EVAL_KICKOFF,
        full_time=Score(home=home_goals, away=away_goals),
        status=MatchStatus.FINISHED,
        ingested_at=when,
        sources=(
            SourceRef(
                provider_id=PROVIDER_ID, provider_native_id=str(fixture_id), retrieved_at=when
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


class TestTrainTrackPromoteAndCite:
    def test_a_tracked_real_training_run_promotes_into_a_citable_model_version(self) -> None:
        tracker = InMemoryExperimentTracker()
        registry = InMemoryModelRegistry()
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
            evaluation = evaluate_match_winner_source(
                "lightgbm_match_winner",
                {eval_fixture: model.predict({"a": 1.5})},
                odds=odds,
                results=results,
                prediction_timestamp=PREDICTION_TIME,
            )
            return {"brier_score": evaluation.backtest.brier_score}

        # --- Commit 3: a real fit + evaluate, tracked.
        run = track_training_run(
            tracker,
            run_id="lightgbm-2026-03-01",
            model_family="lightgbm_match_winner",
            dataset_version_id="gold-2026-03-01",
            feature_set_version="v1",
            train_and_evaluate=_train_and_evaluate,
            config={**_FIT_KWARGS},
            random_seed=7,
        )
        assert run.status is ExperimentStatus.COMPLETED

        # --- Commit 4: promotion.
        entry = promote_run_id(
            "lightgbm-2026-03-01",
            tracker=tracker,
            registry=registry,
            artifact_uri="file:///models/lightgbm-2026-03-01.txt",
            registered_at=REGISTERED_AT,
        )

        assert entry.model_version == "lightgbm_match_winner-lightgbm-2026-03-01"
        assert entry.experiment_run_id == run.run_id

        # --- The point of a model_version: a Prediction can cite it.
        prediction = Prediction(
            fixture_id=eval_fixture,
            runner=MatchWinnerRunner(selection=MatchWinnerSelection.HOME),
            model_version=entry.model_version,
            prediction_timestamp=PREDICTION_TIME,
            predicted_probability=0.62,
            confidence=1.0,
            feature_set="elo_ratings",
            feature_set_version="v1",
        )
        assert prediction.model_version == entry.model_version

        # --- And the audit walks back the whole way, from the string a
        # Prediction carries to the exact data, config, and seed behind it.
        cited = registry.require(prediction.model_version)
        producing_run = tracker.require(cited.experiment_run_id)

        assert producing_run.dataset_version_id == "gold-2026-03-01"
        assert producing_run.feature_set_version == "v1"
        assert producing_run.random_seed == 7
        assert producing_run.config == _FIT_KWARGS
        assert producing_run.metrics["brier_score"] == pytest.approx(run.metrics["brier_score"])

    def test_a_real_failed_training_run_cannot_be_promoted(self) -> None:
        tracker = InMemoryExperimentTracker()
        registry = InMemoryModelRegistry()
        empty_frame = gbm.TrainingFrame(as_of=EVAL_KICKOFF, feature_names=("a",), rows=())

        def _train_and_evaluate() -> dict[str, float]:
            gbm.fit(empty_frame, **_FIT_KWARGS)
            raise AssertionError("unreachable -- fit() must raise on an empty frame first")

        with pytest.raises(DomainError, match="no labelled rows"):
            track_training_run(
                tracker,
                run_id="lightgbm-failed",
                model_family="lightgbm_match_winner",
                dataset_version_id="gold-2026-03-01",
                feature_set_version="v1",
                train_and_evaluate=_train_and_evaluate,
            )

        # The failed attempt is recorded -- and refused promotion.
        assert tracker.require("lightgbm-failed").status is ExperimentStatus.FAILED
        with pytest.raises(DomainError, match="cannot promote experiment run"):
            promote_run_id(
                "lightgbm-failed",
                tracker=tracker,
                registry=registry,
                artifact_uri="file:///models/lightgbm-failed.txt",
                registered_at=REGISTERED_AT,
            )
        assert registry.latest("lightgbm_match_winner") is None

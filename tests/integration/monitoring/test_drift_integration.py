"""Integration test: `monitoring.drift` against a *real*
`models.evaluation.evaluate_match_winner_source()` call (Milestone 15
commit 3).

`tests/unit/monitoring/test_drift.py` already proves `detect_drift_all`/
`drift_against_baseline` correct as pure functions over hand-supplied
metric mappings. What that suite cannot prove is that the composition
this module exists for actually holds: a real evaluation call's real
Brier score/log loss (`backtest.engine.evaluate`'s own arithmetic, not a
fabricated number) flows into a real `DriftReport` unchanged. This is
that proof, in the spirit of M9/M10's own evaluation-integration commits
(`tests/integration/models/test_m9_evaluation_integration.py`,
`test_m10_evaluation_integration.py`) -- no live external service is
touched here (no Postgres), so this is not `pytest.mark.integration`-gated,
matching those two files' own precedent of living under
`tests/integration/` purely for what they exercise, not for a skip
condition.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.types import MatchStatus, Score
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.models.evaluation import evaluate_match_winner_source
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities
from soccer_quant.monitoring.drift import drift_against_baseline

PROVIDER_ID = "drift-integration-test"
KICKOFF_A = datetime(2026, 3, 1, 15, 0, tzinfo=UTC)
KICKOFF_B = datetime(2026, 3, 8, 15, 0, tzinfo=UTC)
PREDICTION_TIME = datetime(2026, 3, 8, 20, 0, tzinfo=UTC)
"""After both kickoffs, so both fixtures' results are eligible -- this
suite evaluates already-finished fixtures, matching a real drift check's
own "re-evaluate the model against fixtures it can now be graded on"
use case."""


class InMemoryRecordRepository[RecordT: CanonicalRecord]:
    """Minimal local fake, the same shape every other test suite in this
    repository defines locally (e.g. `tests/unit/models/conftest.py`)."""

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


def _fixture_id(name: str) -> CanonicalId:
    return derive_canonical_id(EntityType.FIXTURE, name)


def _match_result(
    fixture_id: CanonicalId, *, kickoff: datetime, home: int, away: int
) -> MatchResult:
    return MatchResult(
        fixture_id=fixture_id,
        kickoff_utc=kickoff,
        full_time=Score(home=home, away=away),
        status=MatchStatus.FINISHED,
        ingested_at=kickoff,
        sources=(
            SourceRef(
                provider_id=PROVIDER_ID, provider_native_id=str(fixture_id), retrieved_at=kickoff
            ),
        ),
    )


def _odds_quote(
    fixture_id: CanonicalId, runner: MatchWinnerRunner, price: str, *, observed_at: datetime
) -> OddsQuote:
    return OddsQuote(
        fixture_id=fixture_id,
        bookmaker="TestBook",
        runner=runner,
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=observed_at,
        ingested_at=observed_at,
        sources=(
            SourceRef(
                provider_id=PROVIDER_ID,
                provider_native_id=f"{fixture_id}-{runner.selection}-{observed_at}",
                retrieved_at=observed_at,
            ),
        ),
    )


def _build_real_evaluation() -> tuple[float, float]:
    """A real `evaluate_match_winner_source()` call over two finished
    fixtures -- one the model called correctly, one it did not (an
    overconfident, wrong Home pick) -- so the resulting Brier score/log
    loss are real evaluation arithmetic, not chosen to hit a target
    number. Returns `(brier_score, log_loss)`.
    """
    odds: RecordRepository[OddsQuote] = InMemoryRecordRepository[OddsQuote]()
    results: RecordRepository[MatchResult] = InMemoryRecordRepository[MatchResult]()

    fixture_a = _fixture_id("drift-int-a")
    fixture_b = _fixture_id("drift-int-b")

    # Fixture A: model favours Home (0.70), Home actually wins.
    results.add_all([_match_result(fixture_a, kickoff=KICKOFF_A, home=2, away=0)])
    # Fixture B: model favours Home (0.60), Away actually wins -- the
    # model's confident miss, which is what pulls the real Brier score up.
    results.add_all([_match_result(fixture_b, kickoff=KICKOFF_B, home=0, away=2)])

    for fixture_id, kickoff in ((fixture_a, KICKOFF_A), (fixture_b, KICKOFF_B)):
        signal_time = kickoff - timedelta(hours=2)
        for selection, price in (
            (MatchWinnerSelection.HOME, "1.70"),
            (MatchWinnerSelection.DRAW, "3.80"),
            (MatchWinnerSelection.AWAY, "5.50"),
        ):
            odds.add_all(
                [
                    _odds_quote(
                        fixture_id,
                        MatchWinnerRunner(selection=selection),
                        price,
                        observed_at=signal_time,
                    )
                ]
            )

    probabilities = {
        fixture_a: MatchWinnerProbabilities(home=0.70, draw=0.20, away=0.10),
        fixture_b: MatchWinnerProbabilities(home=0.60, draw=0.25, away=0.15),
    }

    evaluation = evaluate_match_winner_source(
        "drift-integration-model",
        probabilities,
        odds=odds,
        results=results,
        prediction_timestamp=PREDICTION_TIME,
    )
    return evaluation.backtest.brier_score, evaluation.backtest.log_loss


class InMemoryExperimentTracker:
    def __init__(self, run: ExperimentRun) -> None:
        self._run = run

    def record(self, run: ExperimentRun) -> None:  # pragma: no cover - unused
        raise NotImplementedError

    def get(self, run_id: str) -> ExperimentRun | None:
        return self._run if run_id == self._run.run_id else None

    def require(self, run_id: str) -> ExperimentRun:
        run = self.get(run_id)
        assert run is not None
        return run

    def iter_runs(self, *, model_family: str | None = None) -> Iterator[ExperimentRun]:
        yield self._run


def _experiment_run(run_id: str, **metrics: float) -> ExperimentRun:
    return ExperimentRun(
        run_id=run_id,
        model_family="drift-integration-model",
        started_at=PREDICTION_TIME - timedelta(days=30),
        finished_at=PREDICTION_TIME - timedelta(days=30) + timedelta(minutes=5),
        status=ExperimentStatus.COMPLETED,
        dataset_version_id="gold-drift-integration",
        feature_set_version="v1",
        config={},
        random_seed=42,
        metrics=metrics,
    )


class TestDriftAgainstARealEvaluation:
    def test_a_baseline_matching_the_real_evaluation_shows_no_drift(self) -> None:
        brier_score, log_loss = _build_real_evaluation()
        tracker = InMemoryExperimentTracker(
            _experiment_run("run-1", brier_score=brier_score, log_loss=log_loss)
        )

        reports = drift_against_baseline(
            "run-1",
            {"brier_score": brier_score, "log_loss": log_loss},
            tracker=tracker,
            thresholds={"brier_score": 0.02, "log_loss": 0.02},
            evaluated_at=PREDICTION_TIME,
        )

        assert len(reports) == 2
        assert all(report.is_drifting is False for report in reports)
        assert all(report.delta == 0.0 for report in reports)

    def test_a_real_evaluation_far_from_its_training_time_baseline_drifts(self) -> None:
        brier_score, log_loss = _build_real_evaluation()
        # A suspiciously strong training-time baseline -- real evaluation
        # metrics this session's fixture scenario produces are worse than
        # this by construction (Fixture B is a confident wrong pick), so
        # the drift this reports is a genuine movement, not a fabricated one.
        tracker = InMemoryExperimentTracker(
            _experiment_run("run-1", brier_score=0.05, log_loss=0.10)
        )

        reports = drift_against_baseline(
            "run-1",
            {"brier_score": brier_score, "log_loss": log_loss},
            tracker=tracker,
            thresholds={"brier_score": 0.02, "log_loss": 0.02},
            evaluated_at=PREDICTION_TIME,
        )

        by_name = {report.metric_name: report for report in reports}
        assert by_name["brier_score"].current_value == brier_score
        assert by_name["brier_score"].is_drifting is True
        assert by_name["log_loss"].is_drifting is True
        assert all(report.evaluated_at == PREDICTION_TIME for report in reports)

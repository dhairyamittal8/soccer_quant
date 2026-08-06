"""Tests for soccer_quant.registry.promotion.

What is under test is the promotion contract: only a `COMPLETED` run may
become a `model_version`, the derived identity is stable, re-promoting the
same promotion is a no-op rather than a self-collision, and a genuine
conflict still raises. Driven against in-memory fakes written to the real
`ExperimentTracker`/`ModelRegistry` contracts, the same approach
`test_registry_ports.py` and `test_experiment_ports.py` use.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from soccer_quant.core.exceptions import DomainError, ExperimentRunError, ImmutabilityError
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.registry.ports import ModelRegistryEntry
from soccer_quant.registry.promotion import derive_model_version, promote, promote_run_id

REGISTERED_AT = datetime(2026, 8, 6, 12, 0, tzinfo=UTC)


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


@pytest.fixture
def registry() -> InMemoryModelRegistry:
    return InMemoryModelRegistry()


@pytest.fixture
def tracker() -> InMemoryExperimentTracker:
    return InMemoryExperimentTracker()


def run(
    *,
    run_id: str = "run-1",
    model_family: str = "lightgbm_match_winner",
    status: ExperimentStatus = ExperimentStatus.COMPLETED,
) -> ExperimentRun:
    started_at = datetime(2026, 8, 6, 9, 0, tzinfo=UTC)
    return ExperimentRun(
        run_id=run_id,
        model_family=model_family,
        started_at=started_at,
        finished_at=started_at + timedelta(minutes=5),
        status=status,
        dataset_version_id="gold-2026-08-02",
        feature_set_version="v1",
        config={"num_leaves": 63},
        random_seed=42,
        metrics={"brier_score": 0.21},
    )


class TestDeriveModelVersion:
    def test_the_derived_version_pairs_family_with_run_id(self) -> None:
        assert derive_model_version(run()) == "lightgbm_match_winner-run-1"

    def test_derivation_is_stable_for_the_same_run(self) -> None:
        # No clock, no counter -- promoting the same run twice must propose
        # the same identity, not a new one.
        assert derive_model_version(run()) == derive_model_version(run())

    def test_different_runs_derive_different_versions(self) -> None:
        assert derive_model_version(run(run_id="a")) != derive_model_version(run(run_id="b"))


class TestPromoteSuccess:
    def test_a_completed_run_becomes_a_registered_entry(
        self, registry: InMemoryModelRegistry
    ) -> None:
        entry = promote(
            run(),
            registry=registry,
            artifact_uri="file:///models/run-1.pkl",
            registered_at=REGISTERED_AT,
        )

        assert registry.get("lightgbm_match_winner-run-1") == entry

    def test_the_entry_cites_the_run_it_came_from(self, registry: InMemoryModelRegistry) -> None:
        # The whole lineage story: model_version -> experiment_run_id ->
        # the run's own dataset_version_id, config, and seed.
        entry = promote(
            run(run_id="run-42"),
            registry=registry,
            artifact_uri="file:///models/run-42.pkl",
            registered_at=REGISTERED_AT,
        )

        assert entry.experiment_run_id == "run-42"

    def test_the_entry_inherits_the_runs_model_family(
        self, registry: InMemoryModelRegistry
    ) -> None:
        entry = promote(
            run(model_family="bayesian_hierarchical_poisson"),
            registry=registry,
            artifact_uri="file:///models/run-1.pkl",
            registered_at=REGISTERED_AT,
        )

        assert entry.model_family == "bayesian_hierarchical_poisson"

    def test_an_explicit_model_version_overrides_the_derived_one(
        self, registry: InMemoryModelRegistry
    ) -> None:
        # The free-text names this codebase's existing sources already use.
        entry = promote(
            run(),
            registry=registry,
            artifact_uri="file:///models/run-1.pkl",
            model_version="lightgbm_v1",
            registered_at=REGISTERED_AT,
        )

        assert entry.model_version == "lightgbm_v1"
        assert registry.get("lightgbm_v1") is not None

    def test_registered_at_defaults_to_now(self, registry: InMemoryModelRegistry) -> None:
        before = datetime.now(UTC)

        entry = promote(run(), registry=registry, artifact_uri="file:///models/run-1.pkl")

        assert before <= entry.registered_at <= datetime.now(UTC)


class TestPromoteRejectsUnsuccessfulRuns:
    def test_a_failed_run_cannot_be_promoted(self, registry: InMemoryModelRegistry) -> None:
        # A model_version behind a model that never finished training would
        # let every Prediction citing it claim a provenance that does not
        # exist.
        with pytest.raises(DomainError, match="cannot promote experiment run"):
            promote(
                run(status=ExperimentStatus.FAILED),
                registry=registry,
                artifact_uri="file:///models/run-1.pkl",
                registered_at=REGISTERED_AT,
            )

    def test_a_rejected_promotion_registers_nothing(self, registry: InMemoryModelRegistry) -> None:
        with pytest.raises(DomainError):
            promote(
                run(status=ExperimentStatus.FAILED),
                registry=registry,
                artifact_uri="file:///models/run-1.pkl",
                registered_at=REGISTERED_AT,
            )

        assert registry.get("lightgbm_match_winner-run-1") is None


class TestPromoteIsIdempotent:
    def test_re_promoting_the_same_promotion_returns_the_original_entry(
        self, registry: InMemoryModelRegistry
    ) -> None:
        first = promote(
            run(),
            registry=registry,
            artifact_uri="file:///models/run-1.pkl",
            registered_at=REGISTERED_AT,
        )

        second = promote(
            run(),
            registry=registry,
            artifact_uri="file:///models/run-1.pkl",
            registered_at=REGISTERED_AT + timedelta(hours=1),
        )

        # The original registered_at survives: that is when the promotion
        # actually first happened.
        assert second == first
        assert second.registered_at == REGISTERED_AT

    def test_a_retry_on_a_second_clock_reading_does_not_collide(
        self, registry: InMemoryModelRegistry
    ) -> None:
        # Without the identity pre-check this would raise purely because
        # datetime.now() moved between the two calls.
        promote(run(), registry=registry, artifact_uri="file:///models/run-1.pkl")
        promote(run(), registry=registry, artifact_uri="file:///models/run-1.pkl")

        assert registry.get("lightgbm_match_winner-run-1") is not None


class TestPromoteImmutability:
    def test_one_model_version_cannot_point_at_two_different_runs(
        self, registry: InMemoryModelRegistry
    ) -> None:
        promote(
            run(run_id="run-1"),
            registry=registry,
            artifact_uri="file:///models/a.pkl",
            model_version="lightgbm_v1",
            registered_at=REGISTERED_AT,
        )

        with pytest.raises(ImmutabilityError, match="never be reused"):
            promote(
                run(run_id="run-2"),
                registry=registry,
                artifact_uri="file:///models/a.pkl",
                model_version="lightgbm_v1",
                registered_at=REGISTERED_AT,
            )

    def test_one_model_version_cannot_point_at_two_different_artifacts(
        self, registry: InMemoryModelRegistry
    ) -> None:
        promote(
            run(),
            registry=registry,
            artifact_uri="file:///models/a.pkl",
            registered_at=REGISTERED_AT,
        )

        with pytest.raises(ImmutabilityError, match="never be reused"):
            promote(
                run(),
                registry=registry,
                artifact_uri="file:///models/b.pkl",
                registered_at=REGISTERED_AT,
            )

    def test_one_run_may_be_promoted_under_a_second_version(
        self, registry: InMemoryModelRegistry
    ) -> None:
        # Not constrained, and deliberately so: a rename or re-publication
        # is two entries truthfully citing one run.
        promote(
            run(),
            registry=registry,
            artifact_uri="file:///models/run-1.pkl",
            registered_at=REGISTERED_AT,
        )
        second = promote(
            run(),
            registry=registry,
            artifact_uri="file:///models/run-1.pkl",
            model_version="lightgbm_v1",
            registered_at=REGISTERED_AT,
        )

        assert second.experiment_run_id == "run-1"
        assert registry.get("lightgbm_match_winner-run-1") is not None


class TestPromoteRunId:
    def test_it_resolves_the_run_through_the_tracker(
        self, tracker: InMemoryExperimentTracker, registry: InMemoryModelRegistry
    ) -> None:
        tracker.record(run())

        entry = promote_run_id(
            "run-1",
            tracker=tracker,
            registry=registry,
            artifact_uri="file:///models/run-1.pkl",
            registered_at=REGISTERED_AT,
        )

        assert entry.model_version == "lightgbm_match_winner-run-1"
        assert entry.experiment_run_id == "run-1"

    def test_promoting_an_unrecorded_run_fails_loudly(
        self, tracker: InMemoryExperimentTracker, registry: InMemoryModelRegistry
    ) -> None:
        # Fails at the dangling reference, rather than registering an entry
        # whose experiment_run_id points at nothing.
        with pytest.raises(ExperimentRunError, match="does-not-exist"):
            promote_run_id(
                "does-not-exist",
                tracker=tracker,
                registry=registry,
                artifact_uri="file:///models/x.pkl",
                registered_at=REGISTERED_AT,
            )

        assert registry.latest("lightgbm_match_winner") is None

    def test_an_explicit_version_passes_through(
        self, tracker: InMemoryExperimentTracker, registry: InMemoryModelRegistry
    ) -> None:
        tracker.record(run())

        entry = promote_run_id(
            "run-1",
            tracker=tracker,
            registry=registry,
            artifact_uri="file:///models/run-1.pkl",
            model_version="lightgbm_v1",
            registered_at=REGISTERED_AT,
        )

        assert entry.model_version == "lightgbm_v1"

    def test_a_failed_recorded_run_is_still_rejected(
        self, tracker: InMemoryExperimentTracker, registry: InMemoryModelRegistry
    ) -> None:
        tracker.record(run(status=ExperimentStatus.FAILED))

        with pytest.raises(DomainError, match="cannot promote experiment run"):
            promote_run_id(
                "run-1",
                tracker=tracker,
                registry=registry,
                artifact_uri="file:///models/run-1.pkl",
                registered_at=REGISTERED_AT,
            )

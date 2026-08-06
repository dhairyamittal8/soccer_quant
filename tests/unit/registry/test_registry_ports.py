"""Tests for soccer_quant.registry.ports.

Same approach as `tests/unit/experiment/test_experiment_ports.py`: an
in-memory implementation written to the contract exactly, pinning the parts
a real Postgres backend will have to reproduce.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from soccer_quant.core.exceptions import ImmutabilityError, ModelRegistryError
from soccer_quant.registry.ports import ModelRegistry, ModelRegistryEntry

# ---------------------------------------------------------------------------
# In-memory implementation of the port under test — see
# test_experiment_ports.py's own header for why this lives in tests/, not src/.
# ---------------------------------------------------------------------------


class InMemoryModelRegistry:
    """Registry of promoted models."""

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
            raise ModelRegistryError(f"no model registered as {model_version!r}")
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


def entry(
    *,
    model_version: str = "lightgbm_match_winner-v1",
    model_family: str = "lightgbm_match_winner",
    experiment_run_id: str = "run-1",
    registered_at: datetime = datetime(2026, 8, 6, 9, 0, tzinfo=UTC),
    artifact_uri: str = "file:///models/lightgbm_match_winner-v1.pkl",
) -> ModelRegistryEntry:
    return ModelRegistryEntry(
        model_version=model_version,
        model_family=model_family,
        experiment_run_id=experiment_run_id,
        registered_at=registered_at,
        artifact_uri=artifact_uri,
    )


class TestPortIsSatisfiable:
    def test_the_in_memory_implementation_satisfies_the_port(
        self, registry: InMemoryModelRegistry
    ) -> None:
        port: ModelRegistry = registry

        assert isinstance(port, ModelRegistry)


class TestModelRegistryWrites:
    def test_registering_is_idempotent(self, registry: InMemoryModelRegistry) -> None:
        registry.register(entry())
        registry.register(entry())

        assert registry.get("lightgbm_match_winner-v1") is not None

    def test_a_model_version_cannot_be_reused_for_different_contents(
        self, registry: InMemoryModelRegistry
    ) -> None:
        # A reusable model_version would let two different Predictions each
        # cite it while meaning different weights.
        registry.register(entry(artifact_uri="file:///models/a.pkl"))

        with pytest.raises(ImmutabilityError, match="never be reused"):
            registry.register(entry(artifact_uri="file:///models/b.pkl"))


class TestModelRegistryReads:
    def test_an_absent_model_reads_as_none(self, registry: InMemoryModelRegistry) -> None:
        assert registry.get("does-not-exist") is None

    def test_requiring_an_absent_model_fails_loudly(self, registry: InMemoryModelRegistry) -> None:
        # A pricing pipeline pinned to a model_version that does not exist
        # must stop, not silently fall back to whatever is available.
        with pytest.raises(ModelRegistryError, match="does-not-exist"):
            registry.require("does-not-exist")

    def test_requiring_a_present_model_returns_it(self, registry: InMemoryModelRegistry) -> None:
        registry.register(entry())

        assert registry.require("lightgbm_match_winner-v1").model_version == (
            "lightgbm_match_winner-v1"
        )


class TestModelRegistryLatest:
    def test_latest_returns_the_most_recently_registered_entry(
        self, registry: InMemoryModelRegistry
    ) -> None:
        base = datetime(2026, 8, 6, 9, 0, tzinfo=UTC)
        registry.register(entry(model_version="v1", registered_at=base))
        registry.register(entry(model_version="v2", registered_at=base + timedelta(days=1)))

        latest = registry.latest("lightgbm_match_winner")

        assert latest is not None
        assert latest.model_version == "v2"

    def test_latest_is_scoped_to_one_model_family(self, registry: InMemoryModelRegistry) -> None:
        registry.register(entry(model_version="v1", model_family="lightgbm_match_winner"))

        assert registry.latest("bayesian_hierarchical_poisson") is None


class TestModelRegistryEntry:
    def test_lineage_points_at_the_producing_experiment_run(self) -> None:
        # What makes provenance a query rather than an archaeology project:
        # config, seed, and data version live once, on the ExperimentRun,
        # and are reachable from the registry entry by this one reference.
        built = entry(experiment_run_id="run-42")

        assert built.experiment_run_id == "run-42"

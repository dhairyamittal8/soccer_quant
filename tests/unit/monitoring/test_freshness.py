"""Tests for soccer_quant.monitoring.freshness.

`check_freshness` is under test directly as a pure function; `check_all`
is under test against a local in-memory `DatasetVersionRepository` fake,
the same "each test file defines its own fake" convention M7's own
completion commit established (`root conftest.py`'s rule that shared
fakes deliberately do not live there).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from soccer_quant.core.exceptions import DomainError, ImmutabilityError
from soccer_quant.data.storage.ports import DatasetVersion
from soccer_quant.monitoring.freshness import check_all, check_freshness

BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def _version(
    *, version_id: str = "gold-1", dataset_name: str = "market_odds", created_at: datetime = BASE
) -> DatasetVersion:
    return DatasetVersion(
        version_id=version_id,
        dataset_name=dataset_name,
        created_at=created_at,
        schema_version="1",
        row_count=100,
        source_content_hashes=("a" * 64,),
    )


class InMemoryDatasetVersionRepository:
    """Minimal local fake -- only `.latest` is exercised by this module,
    but the full `DatasetVersionRepository` shape is implemented so this
    satisfies the Protocol structurally, matching
    `tests/unit/data/feature_store/test_snapshot.py`'s own fake."""

    def __init__(self, *versions: DatasetVersion) -> None:
        self._versions: dict[str, DatasetVersion] = {v.version_id: v for v in versions}

    def register(self, version: DatasetVersion) -> None:
        existing = self._versions.get(version.version_id)
        if existing is not None and existing != version:
            raise ImmutabilityError(f"{version.version_id!r} already registered")
        self._versions[version.version_id] = version

    def get(self, version_id: str) -> DatasetVersion | None:
        return self._versions.get(version_id)

    def require(self, version_id: str) -> DatasetVersion:
        version = self.get(version_id)
        assert version is not None
        return version

    def latest(self, dataset_name: str) -> DatasetVersion | None:
        matching = [v for v in self._versions.values() if v.dataset_name == dataset_name]
        if not matching:
            return None
        return max(matching, key=lambda v: v.created_at)


class TestCheckFreshness:
    def test_never_registered_reports_maximally_stale(self) -> None:
        report = check_freshness("market_odds", None, as_of=BASE, max_age=timedelta(hours=24))

        assert report.latest_version_id is None
        assert report.age is None
        assert report.is_stale is True

    def test_a_fresh_version_reports_its_own_age(self) -> None:
        version = _version(created_at=BASE - timedelta(hours=2))

        report = check_freshness("market_odds", version, as_of=BASE, max_age=timedelta(hours=24))

        assert report.latest_version_id == "gold-1"
        assert report.age == timedelta(hours=2)
        assert report.is_stale is False

    def test_an_old_version_is_stale(self) -> None:
        version = _version(created_at=BASE - timedelta(hours=48))

        report = check_freshness("market_odds", version, as_of=BASE, max_age=timedelta(hours=24))

        assert report.is_stale is True

    def test_age_exactly_at_max_age_is_not_stale(self) -> None:
        version = _version(created_at=BASE - timedelta(hours=24))

        report = check_freshness("market_odds", version, as_of=BASE, max_age=timedelta(hours=24))

        assert report.age == timedelta(hours=24)
        assert report.is_stale is False

    def test_a_version_created_after_as_of_raises(self) -> None:
        # Clock skew / a stale `as_of` -- a real invariant violation, not a
        # staleness finding `FreshnessReport` can represent honestly.
        version = _version(created_at=BASE + timedelta(hours=1))

        with pytest.raises(DomainError, match="clock skew"):
            check_freshness("market_odds", version, as_of=BASE, max_age=timedelta(hours=24))

    def test_checked_at_is_the_as_of_instant(self) -> None:
        report = check_freshness("market_odds", None, as_of=BASE, max_age=timedelta(hours=24))

        assert report.checked_at == BASE

    def test_dataset_name_is_reported_even_when_never_registered(self) -> None:
        report = check_freshness("elo_ratings", None, as_of=BASE, max_age=timedelta(hours=24))

        assert report.dataset_name == "elo_ratings"


class TestCheckAll:
    def test_one_report_per_configured_dataset(self) -> None:
        repository = InMemoryDatasetVersionRepository(
            _version(
                version_id="v1", dataset_name="market_odds", created_at=BASE - timedelta(hours=1)
            ),
        )

        reports = check_all(
            repository,
            max_age_by_dataset={
                "market_odds": timedelta(hours=24),
                "elo_ratings": timedelta(hours=24),
            },
            as_of=BASE,
        )

        by_name = {r.dataset_name: r for r in reports}
        assert len(reports) == 2
        assert by_name["market_odds"].is_stale is False
        assert by_name["elo_ratings"].is_stale is True  # never registered

    def test_the_most_recent_version_of_a_dataset_is_used(self) -> None:
        repository = InMemoryDatasetVersionRepository(
            _version(version_id="older", created_at=BASE - timedelta(hours=48)),
            _version(version_id="newer", created_at=BASE - timedelta(hours=1)),
        )

        (report,) = check_all(
            repository,
            max_age_by_dataset={"market_odds": timedelta(hours=24)},
            as_of=BASE,
        )

        assert report.latest_version_id == "newer"
        assert report.is_stale is False

    def test_empty_configuration_reports_nothing(self) -> None:
        repository = InMemoryDatasetVersionRepository()

        reports = check_all(repository, max_age_by_dataset={}, as_of=BASE)

        assert reports == ()

    def test_every_report_shares_the_same_as_of(self) -> None:
        repository = InMemoryDatasetVersionRepository(
            _version(version_id="v1", dataset_name="market_odds"),
            _version(version_id="v2", dataset_name="elo_ratings"),
        )

        reports = check_all(
            repository,
            max_age_by_dataset={
                "market_odds": timedelta(hours=24),
                "elo_ratings": timedelta(hours=24),
            },
            as_of=BASE,
        )

        assert all(report.checked_at == BASE for report in reports)

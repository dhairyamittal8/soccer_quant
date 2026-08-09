"""Data freshness monitoring: how stale each named Gold dataset is, right
now (Milestone 15 commit 2).

Composes `data.storage.ports.DatasetVersionRepository` exactly as it
stands (M2/M4/M5) -- no new repository method, no new storage backend.
`DatasetVersionRepository.latest(dataset_name)`'s own docstring already
draws the line this module stands on: *"For live pipelines, which
legitimately want current data ... **Not for backtests or training
runs**"* -- a point-in-time reconstruction (`known_at`, `PointInTimeView`)
answers "what did we know as of some past instant," which is a different
question from the one freshness monitoring asks: *"as of right now, how
current is what we have?"* `check_freshness`/`check_all` therefore read
`.latest()` deliberately, not a point-in-time cutoff -- that is the
explicit semantic this module operates under, not an oversight of the
point-in-time discipline `ARCHITECTURE.md` establishes everywhere else.

`as_of` is passed in by every caller rather than read from the wall clock
internally, the same deterministic-time discipline every timestamped
computation in this codebase already follows (`TerminalState._on_event`'s
`monotonic`-clock latency measurement, `backtest.engine`'s signal-time
cutoff) -- a freshness check is trivially unit-testable only if "now" is a
parameter, not an ambient global.

**Staleness is data, not an error** (`monitoring.ports.FreshnessReport`'s
own docstring: "a real, reportable finding ... not an error") -- neither
function here raises because a dataset turns out to be stale or missing.
What *does* raise, loudly, via `core.exceptions.DomainError`: a registered
snapshot whose `created_at` is after `as_of`. That is not a stale-data
finding, it is a clock-skew/data-integrity impossibility no `FreshnessReport`
can honestly represent (a negative age), and `check_freshness` refuses to
manufacture one silently.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.storage.ports import DatasetVersion, DatasetVersionRepository
from soccer_quant.monitoring.ports import FreshnessReport


def check_freshness(
    dataset_name: str,
    version: DatasetVersion | None,
    *,
    as_of: UtcDatetime,
    max_age: timedelta,
) -> FreshnessReport:
    """One dataset's freshness as of `as_of`.

    Args:
        dataset_name: The name to report under. Not read off `version`
            (which may be `None`) so a caller can report on a dataset that
            has never been registered at all under its own configured name.
        version: `DatasetVersionRepository.latest(dataset_name)`'s result,
            or `None` if nothing has ever been registered -- passed in
            rather than looked up here so this function stays a pure,
            trivially-testable reduction; `check_all` is what actually
            calls `.latest()`.
        as_of: The instant freshness is evaluated as of -- this function's
            own point-in-time anchor, distinct from `version.created_at`
            (when the snapshot was actually published).
        max_age: How old `version` may be before it counts as stale.

    Returns:
        A `FreshnessReport`. `age`/`latest_version_id` are both `None`
        exactly when `version` is `None` -- there is nothing to measure
        the age of, which is itself the maximally-stale finding
        (`FreshnessReport.is_stale`'s own contract).

    Raises:
        DomainError: If `version.created_at` is after `as_of` -- a
            snapshot cannot have been published after the instant this
            check claims to run at. A real invariant violation (clock
            skew, or a caller passing a stale `as_of`), not a staleness
            finding this report type can represent.
    """
    if version is None:
        return FreshnessReport(
            dataset_name=dataset_name,
            latest_version_id=None,
            checked_at=as_of,
            age=None,
            max_age=max_age,
        )

    age = as_of - version.created_at
    if age < timedelta(0):
        raise DomainError(
            f"dataset {dataset_name!r} version {version.version_id!r} was created at "
            f"{version.created_at.isoformat()}, after the freshness check instant "
            f"{as_of.isoformat()} -- clock skew or a stale `as_of`, not a real age"
        )

    return FreshnessReport(
        dataset_name=dataset_name,
        latest_version_id=version.version_id,
        checked_at=as_of,
        age=age,
        max_age=max_age,
    )


def check_all(
    repository: DatasetVersionRepository,
    *,
    max_age_by_dataset: Mapping[str, timedelta],
    as_of: UtcDatetime,
) -> tuple[FreshnessReport, ...]:
    """`check_freshness` for every configured dataset, in `max_age_by_dataset`'s
    own iteration order.

    Args:
        repository: Queried once per configured dataset name via `.latest`
            -- the only `DatasetVersionRepository` method this module
            calls.
        max_age_by_dataset: Which datasets to check and how stale each may
            get before it is reported stale --
            `config.settings.MonitoringSettings.freshness_max_age`
            (configuration, not code, matching `StakingSettings`' own
            precedent for the Kelly fraction). Empty is valid: no dataset
            is monitored until an environment actually configures one.
        as_of: Passed straight through to every `check_freshness` call, so
            every report in the returned tuple shares one consistent
            "now" rather than drifting across however long the loop takes.
    """
    return tuple(
        check_freshness(
            dataset_name,
            repository.latest(dataset_name),
            as_of=as_of,
            max_age=max_age,
        )
        for dataset_name, max_age in max_age_by_dataset.items()
    )

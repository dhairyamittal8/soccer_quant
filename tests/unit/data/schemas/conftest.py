"""Shared fixtures for the canonical schema tests.

Test packages here are not importable packages (no `__init__.py`, matching the
rest of the suite), so shared values are provided as fixtures rather than
imported constants.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from soccer_quant.data.schemas.envelope import SourceRef


@pytest.fixture
def ingested_at() -> datetime:
    """A fixed, timezone-aware ingestion timestamp.

    Fixed rather than `now()` so that a failure is reproducible and so that
    nothing in the suite accidentally depends on the current time.
    """
    return datetime(2026, 8, 2, 12, 0, tzinfo=UTC)


@pytest.fixture
def source(ingested_at: datetime) -> SourceRef:
    """A minimal, valid provenance reference.

    Every canonical record requires at least one source, so nearly every test
    in this package needs one; its contents are almost never what the test is
    about.
    """
    return SourceRef(
        provider_id="football_data_co_uk",
        provider_native_id="E0-2025-ARS-CHE",
        provider_native_name="Arsenal",
        retrieved_at=ingested_at,
    )

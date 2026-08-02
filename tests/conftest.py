"""Fixtures shared across the whole suite.

Test directories are not importable packages (no `__init__.py`, so that a
module's identity comes from pytest's collection rather than from the import
system), which means shared *values* have to travel as fixtures rather than as
imported constants. The root conftest is the one place visible to every test,
so anything needed in more than one package lives here.

Shared *classes* — fakes, stub records — deliberately do not live here. They
stay in the module that tests them, so that a fake grown for one test cannot
quietly change the meaning of another.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from soccer_quant.data.schemas.envelope import SourceRef


@pytest.fixture
def ingested_at() -> datetime:
    """A fixed, timezone-aware ingestion timestamp.

    Fixed rather than `now()` so a failure is reproducible, and so nothing in
    the suite accidentally depends on the wall clock.
    """
    return datetime(2026, 8, 2, 12, 0, tzinfo=UTC)


@pytest.fixture
def source(ingested_at: datetime) -> SourceRef:
    """A minimal, valid provenance reference.

    Every canonical record requires at least one source, so most tests that
    build a record need one; its contents are almost never what the test is
    about.
    """
    return SourceRef(
        provider_id="football_data_co_uk",
        provider_native_id="E0-2025-ARS-CHE",
        provider_native_name="Arsenal",
        retrieved_at=ingested_at,
    )

"""One odds sweep or scores sweep across the configured sports."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.db import utc_now
from soccer_quant.arbforge.fetcher.normalize import normalize_odds, normalize_scores
from soccer_quant.arbforge.fetcher.odds_api import CreditReserveError, OddsApiClient
from soccer_quant.arbforge.fetcher.store import IngestSummary, ingest_odds, ingest_scores
from soccer_quant.core.exceptions import ProviderError


@dataclass(slots=True)
class SweepReport:
    summaries: dict[str, IngestSummary] = field(default_factory=dict)
    new_results: dict[str, int] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    stopped_on_reserve: bool = False
    credits_remaining: int | None = None


def odds_sweep(
    client: OddsApiClient,
    conn: sqlite3.Connection,
    settings: ArbForgeSettings,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> SweepReport:
    """Fetch odds for every configured sport.

    A provider error for one sport is recorded and the sweep moves on. The
    credit reserve stops the whole sweep.
    """
    report = SweepReport()
    for sport in settings.sports:
        try:
            result = client.get_odds(sport, markets=settings.markets, bookmakers=settings.all_books)
        except CreditReserveError as exc:
            report.errors[sport] = str(exc)
            report.stopped_on_reserve = True
            break
        except ProviderError as exc:
            report.errors[sport] = str(exc)
            continue
        report.summaries[sport] = ingest_odds(
            conn, result, normalize_odds(result.payload), fetched_at=clock()
        )
    report.credits_remaining = client.last_remaining
    return report


def scores_sweep(
    client: OddsApiClient,
    conn: sqlite3.Connection,
    settings: ArbForgeSettings,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> SweepReport:
    report = SweepReport()
    for sport in settings.sports:
        try:
            result = client.get_scores(sport)
        except CreditReserveError as exc:
            report.errors[sport] = str(exc)
            report.stopped_on_reserve = True
            break
        except ProviderError as exc:
            report.errors[sport] = str(exc)
            continue
        report.new_results[sport] = ingest_scores(
            conn, result, normalize_scores(result.payload), fetched_at=clock()
        )
    report.credits_remaining = client.last_remaining
    return report

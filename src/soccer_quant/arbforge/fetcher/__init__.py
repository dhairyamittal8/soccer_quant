"""The Odds API v4 into SQLite. See the `odds-api-ingest` skill for quota rules."""

from __future__ import annotations

from soccer_quant.arbforge.fetcher.normalize import (
    EventRow,
    NormalizedOdds,
    QuoteRow,
    ScoreRow,
    normalize_odds,
    normalize_scores,
)
from soccer_quant.arbforge.fetcher.odds_api import (
    ApiResult,
    CreditReserveError,
    CreditUsage,
    OddsApiClient,
    redact_url,
)
from soccer_quant.arbforge.fetcher.store import IngestSummary, ingest_odds, ingest_scores
from soccer_quant.arbforge.fetcher.sweep import SweepReport, odds_sweep, scores_sweep

__all__ = [
    "ApiResult",
    "CreditReserveError",
    "CreditUsage",
    "EventRow",
    "IngestSummary",
    "NormalizedOdds",
    "OddsApiClient",
    "QuoteRow",
    "ScoreRow",
    "SweepReport",
    "ingest_odds",
    "ingest_scores",
    "normalize_odds",
    "normalize_scores",
    "odds_sweep",
    "redact_url",
    "scores_sweep",
]

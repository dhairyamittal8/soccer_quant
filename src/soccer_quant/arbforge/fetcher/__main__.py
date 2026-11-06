"""CLI: `python -m soccer_quant.arbforge.fetcher {cost,odds,scores}`.

- `cost`: print the estimated credits per odds sweep. Makes no network call.
- `odds`: run one odds sweep into the SQLite store.
- `scores`: fetch recent final scores, used to settle the paper ledger.

To repeat, schedule it externally (cron etc.) per the budget rules in the
`odds-api-ingest` skill. There is no built-in tight loop, deliberately: an
accidental 30-second loop would burn a month of credits in minutes.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.db import connect
from soccer_quant.arbforge.fetcher.odds_api import PROVIDER_ID, OddsApiClient
from soccer_quant.arbforge.fetcher.sweep import SweepReport, odds_sweep, scores_sweep
from soccer_quant.config.settings import load_settings
from soccer_quant.data.providers.http import HttpClient, HttpxClient


def _print_report(report: SweepReport) -> None:
    for sport, s in report.summaries.items():
        print(
            f"{sport}: events={s.events} quotes_new={s.quotes_inserted} "
            f"dup={s.quotes_duplicate} rejected={s.rejected}"
        )
    for sport, n in report.new_results.items():
        print(f"{sport}: new_results={n}")
    for sport, err in report.errors.items():
        print(f"{sport}: ERROR {err}", file=sys.stderr)
    print(f"credits_remaining={report.credits_remaining}")
    if report.stopped_on_reserve:
        print("STOPPED: credit reserve reached", file=sys.stderr)


def main(argv: Sequence[str] | None = None, *, http: HttpClient | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arbforge-fetch", description=__doc__)
    parser.add_argument("command", choices=["cost", "odds", "scores"])
    args = parser.parse_args(argv)
    settings: ArbForgeSettings = load_settings().arbforge

    if args.command == "cost":
        print(
            f"sports={len(settings.sports)} markets={len(settings.markets)} "
            f"books={len(settings.all_books)} (groups={settings.book_groups}) "
            f"=> ~{settings.credits_per_sweep} credits per odds sweep"
        )
        return 0

    client = OddsApiClient(
        http or HttpxClient(PROVIDER_ID),
        api_key=settings.odds_api_key,
        min_credits_reserve=settings.min_credits_reserve,
    )
    conn = connect(settings.db_path)
    try:
        sweep = odds_sweep if args.command == "odds" else scores_sweep
        report = sweep(client, conn, settings)
    finally:
        conn.close()
    _print_report(report)
    return 1 if report.stopped_on_reserve or (report.errors and not report.summaries) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

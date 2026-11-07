"""CLI: `python -m soccer_quant.arbforge.fetcher {cost,odds,scores,events,plan,due,record,tick}`.

- `cost`: print the estimated credits per odds sweep. Makes no network call.
- `odds`: run one odds sweep into the SQLite store.
- `scores`: fetch recent final scores, used to settle the paper ledger.
- `events`: refresh kickoff times from the **free** events endpoint (no credits).
- `plan`: show the credit-aware fetch schedule (closing sweeps first).
- `record`: save a real odds response per sport as a test fixture, checked
  against the response contract (`fetcher.contract`).
- `tick`: one cron tick of the whole paper loop: `due`, then scan and log
  flags, record closing lines, fetch scores only when unsettled flagged
  matches should be over (at most hourly per league), and settle.
- `due`: run the planned fetches that are due now. Point cron at this
  every ~5 minutes: `*/5 * * * * uv run python -m soccer_quant.arbforge.fetcher due`.

There is no built-in tight loop, deliberately: an accidental 30-second loop
would burn a month of credits in minutes. Use `due` from cron instead: it
spends credits only on planned, budgeted fetches, each run once.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import sqlite3
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.db import connect, utc_now
from soccer_quant.arbforge.fetcher.contract import check_odds
from soccer_quant.arbforge.fetcher.normalize import normalize_events
from soccer_quant.arbforge.fetcher.odds_api import PROVIDER_ID, OddsApiClient
from soccer_quant.arbforge.fetcher.planner import (
    MAX_SCORE_ATTEMPTS,
    FetchPlan,
    done_keys,
    due_fetches,
    kickoffs_from_db,
    last_credits_remaining,
    mark_ran,
    plan_fetches,
    sports_needing_events,
    sports_needing_scores,
    stuck_events,
)
from soccer_quant.arbforge.fetcher.store import ingest_events, record_fetch
from soccer_quant.arbforge.fetcher.sweep import SweepReport, odds_sweep, scores_sweep
from soccer_quant.config.settings import load_settings
from soccer_quant.core.exceptions import ProviderError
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


def _plan(
    conn: sqlite3.Connection, settings: ArbForgeSettings, *, now: datetime | None = None
) -> FetchPlan:
    now = now or utc_now()
    return plan_fetches(
        kickoffs_from_db(conn, now=now),
        now=now,
        settings=settings,
        credits_remaining=last_credits_remaining(conn),
        done=done_keys(conn),
    )


def _print_plan(plan: FetchPlan) -> None:
    for f in plan.fetches:
        print(f"{f.at.isoformat()}  {f.sport_key:<28} {f.kind:<9} ~{f.credits} credits")
    print(f"planned={len(plan.fetches)} credits~{plan.credits} budget={plan.budget}")
    for f in plan.dropped:
        print(f"DROPPED (budget) {f.at.isoformat()} {f.sport_key} {f.kind}", file=sys.stderr)


def _events(client: OddsApiClient, conn: sqlite3.Connection, settings: ArbForgeSettings) -> int:
    """Refresh kickoff times from the free events endpoint."""
    errors = 0
    for sport in settings.sports:
        try:
            result = client.get_events(sport)
        except ProviderError as exc:
            print(f"{sport}: ERROR {exc}", file=sys.stderr)
            errors += 1
            continue
        n = ingest_events(conn, result, normalize_events(result.payload), fetched_at=utc_now())
        print(f"{sport}: events={n}")
    return 1 if errors == len(settings.sports) else 0


def _due(client: OddsApiClient, conn: sqlite3.Connection, settings: ArbForgeSettings) -> int:
    """Run planned fetches that are due now (call from cron every ~5 minutes)."""
    now = utc_now()
    due = due_fetches(conn, _plan(conn, settings, now=now), now=now)
    for fetch in due:
        report = odds_sweep(
            client, conn, settings.model_copy(update={"sports": (fetch.sport_key,)})
        )
        _print_report(report)
        if fetch.sport_key in report.summaries:
            mark_ran(conn, fetch, now=now)  # failed sweeps stay due and are retried
        if report.stopped_on_reserve:
            return 1
    print(f"due={len(due)}")
    return 0


def _record(
    client: OddsApiClient, conn: sqlite3.Connection, settings: ArbForgeSettings, out_dir: Path
) -> int:
    """Save one real odds response per sport as a test fixture and check it
    against the contract. The payload never contains the API key (it only
    travels in the request URL), but it is checked anyway before writing."""
    key = settings.odds_api_key.get_secret_value()
    out_dir.mkdir(parents=True, exist_ok=True)
    status = 0
    for sport in settings.sports:
        result = client.get_odds(sport, markets=settings.markets, bookmakers=settings.all_books)
        with conn:  # credit burn is reported like any other fetch (CLAUDE.md rule 8)
            record_fetch(conn, result, fetched_at=utc_now(), event_count=len(result.payload))
        text = json.dumps(result.payload, indent=1)
        if key and key in text:
            print(f"{sport}: REFUSED to write: payload contains the API key", file=sys.stderr)
            return 2
        problems = check_odds(result.payload)
        path = out_dir / f"recorded_odds_{sport}.json"
        path.write_text(text + "\n")
        print(
            f"{sport}: wrote {path} events={len(result.payload)} contract_problems={len(problems)}"
        )
        for p in problems[:20]:
            print(f"  contract: {p}", file=sys.stderr)
        status = status or (1 if problems else 0)
    return status


@contextmanager
def _tick_lock(db_path: Path) -> Iterator[bool]:
    """Non-blocking exclusive lock next to the DB, so a slow tick and the next
    cron tick never run the loop at the same time (review 4 #3)."""
    lock_path = Path(f"{db_path}.tick.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _tick(client: OddsApiClient, conn: sqlite3.Connection, settings: ArbForgeSettings) -> int:
    """One cron tick of the whole paper loop (paper only; nothing is placed):
    kickoffs from the free events endpoint (every 6h) -> planned odds sweeps
    -> scan + log flags -> closing lines -> scores (only when unsettled
    flagged matches should be over, at most hourly per league) -> settle."""
    from soccer_quant.arbforge.__main__ import EV_METHOD_NAME, gate_passed
    from soccer_quant.arbforge.paper import capture_closing_lines, log_scan, settle_bets
    from soccer_quant.arbforge.scanner import scan

    stale = sports_needing_events(conn, settings.sports, now=utc_now())
    if stale:  # free endpoint: keeps the planner's kickoffs current
        try:
            _events(client, conn, settings.model_copy(update={"sports": tuple(stale)}))
        except Exception as exc:  # a bad events payload must not stop the loop
            print(
                f"tick: events refresh failed ({type(exc).__name__}); continuing", file=sys.stderr
            )
    status = _due(client, conn, settings)
    now = utc_now()
    result = scan(conn, settings, now=now)
    logged = log_scan(conn, result, ev_trusted=gate_passed(conn, EV_METHOD_NAME))
    closing = capture_closing_lines(conn, settings, now=now)
    sports = sports_needing_scores(conn, now=now)
    if sports and status == 0:
        report = scores_sweep(client, conn, settings.model_copy(update={"sports": tuple(sports)}))
        _print_report(report)
        status = 1 if report.stopped_on_reserve else 0
    settled = settle_bets(conn, now=utc_now())  # after the scores fetch, not before
    stuck = stuck_events(conn, now=now)
    print(
        f"tick: flags new={logged.new_bets} closes={closing.captured} "
        f"(missing {closing.missing}) scores={','.join(sports) or '-'} settled={settled}"
        + (
            f" STUCK (no result after {MAX_SCORE_ATTEMPTS} tries)={','.join(stuck)}"
            if stuck
            else ""
        )
        + (f" HALT: {result.halt}" if result.halt else "")
    )
    return status


def main(argv: Sequence[str] | None = None, *, http: HttpClient | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arbforge-fetch", description=__doc__)
    parser.add_argument(
        "command",
        choices=["cost", "odds", "scores", "events", "plan", "due", "record", "tick"],
    )
    parser.add_argument(
        "--fixture-dir",
        type=Path,
        default=Path("tests/fixtures/arbforge/odds_api"),
        help="record: where to save the response payload",
    )
    args = parser.parse_args(argv)
    settings: ArbForgeSettings = load_settings().arbforge

    if args.command == "plan":
        conn = connect(settings.db_path)
        try:
            plan = _plan(conn, settings)
        finally:
            conn.close()
        _print_plan(plan)
        return 0

    if args.command == "cost":
        print(
            f"sports={len(settings.sports)} markets={len(settings.markets)} "
            f"books={len(settings.all_books)} (groups={settings.book_groups}) "
            f"=> ~{settings.credits_per_sweep} credits per odds sweep"
        )
        return 0

    conn = connect(settings.db_path)
    client = OddsApiClient(
        http or HttpxClient(PROVIDER_ID),
        api_key=settings.odds_api_key,
        min_credits_reserve=settings.min_credits_reserve,
        known_remaining=last_credits_remaining(conn),
    )
    try:
        if args.command == "events":
            return _events(client, conn, settings)
        if args.command == "due":
            return _due(client, conn, settings)
        if args.command == "tick":
            with _tick_lock(settings.db_path) as acquired:
                if not acquired:
                    print("tick: another tick is still running; skipped")
                    return 0
                return _tick(client, conn, settings)
        if args.command == "record":
            return _record(client, conn, settings, args.fixture_dir)
        sweep = odds_sweep if args.command == "odds" else scores_sweep
        report = sweep(client, conn, settings)
    finally:
        conn.close()
    _print_report(report)
    return 1 if report.stopped_on_reserve or (report.errors and not report.summaries) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

"""Credit-aware fetch planning.

Inputs are kickoff times already in the DB (from the **free** `/events`
endpoint) and the last known `credits_remaining`. The output is a schedule
of odds fetches per sport, in priority order:

1. **closing**: one sweep `closing_lead` before each kickoff *cluster*
   (kickoffs within `cluster_gap` share one sweep). Closing lines drive CLV,
   the single most important signal, so they are never dropped first.
2. **prematch**: one sweep per sport `prematch_lead` before its first
   kickoff in the horizon, plus one per extra day of fixtures.

If the plan costs more than `credits_remaining - reserve`, prematch sweeps
are dropped first, latest first, then closing sweeps, latest first. The
plan says what was dropped (CLAUDE.md rule 8: report credit burn honestly).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.db import from_iso, to_iso


@dataclass(frozen=True, slots=True)
class PlannedFetch:
    at: datetime
    sport_key: str
    kind: str
    """'closing' or 'prematch'."""
    credits: int
    deadline: datetime
    """Past this, the fetch is pointless and is skipped (kickoff for a closing
    sweep, the first closing sweep for a prematch one)."""


@dataclass(slots=True)
class FetchPlan:
    fetches: list[PlannedFetch] = field(default_factory=list)
    dropped: list[PlannedFetch] = field(default_factory=list)
    budget: int | None = None

    @property
    def credits(self) -> int:
        return sum(f.credits for f in self.fetches)


def _clusters(kickoffs: list[datetime], gap: timedelta) -> list[datetime]:
    """Earliest kickoff of each cluster of kickoffs closer than `gap`."""
    starts: list[datetime] = []
    last: datetime | None = None
    for k in sorted(kickoffs):
        if last is None or k - last > gap:
            starts.append(k)
        last = k
    return starts


def plan_fetches(
    kickoffs: dict[str, list[datetime]],
    *,
    now: datetime,
    settings: ArbForgeSettings,
    credits_remaining: int | None,
    horizon: timedelta = timedelta(hours=48),
    closing_lead: timedelta = timedelta(minutes=5),
    prematch_lead: timedelta = timedelta(hours=6),
    cluster_gap: timedelta = timedelta(minutes=45),
) -> FetchPlan:
    cost = len(settings.markets) * settings.book_groups
    closing: list[PlannedFetch] = []
    prematch: list[PlannedFetch] = []
    for sport in settings.sports:
        upcoming = [k for k in kickoffs.get(sport, []) if now < k <= now + horizon]
        if not upcoming:
            continue
        for start in _clusters(upcoming, cluster_gap):
            closing.append(PlannedFetch(start - closing_lead, sport, "closing", cost, start))
        days = sorted({k.date() for k in upcoming})
        for day in days:
            first = min(k for k in upcoming if k.date() == day)
            # Deterministic time (never "now"): the run-once key must be stable
            # across cron ticks, or a late prematch sweep would repeat every tick.
            prematch.append(
                PlannedFetch(first - prematch_lead, sport, "prematch", cost, first - closing_lead)
            )

    plan = FetchPlan()
    budget = None if credits_remaining is None else credits_remaining - settings.min_credits_reserve
    plan.budget = budget
    keep_closing = sorted(closing, key=lambda f: f.at)
    keep_prematch = sorted(prematch, key=lambda f: f.at)
    if budget is not None:
        while keep_prematch and cost * (len(keep_closing) + len(keep_prematch)) > budget:
            plan.dropped.append(keep_prematch.pop())
        while keep_closing and cost * len(keep_closing) > budget:
            plan.dropped.append(keep_closing.pop())
    plan.fetches = sorted([*keep_closing, *keep_prematch], key=lambda f: (f.at, f.sport_key))
    return plan


def kickoffs_from_db(conn: sqlite3.Connection, *, now: datetime) -> dict[str, list[datetime]]:
    out: dict[str, list[datetime]] = {}
    for r in conn.execute(
        "SELECT sport_key, commence_time FROM events WHERE commence_time > ?", (to_iso(now),)
    ):
        out.setdefault(r["sport_key"], []).append(from_iso(r["commence_time"]))
    return out


def last_credits_remaining(conn: sqlite3.Connection) -> int | None:
    row = conn.execute(
        """SELECT credits_remaining FROM api_fetches WHERE credits_remaining IS NOT NULL
           ORDER BY fetch_id DESC LIMIT 1"""
    ).fetchone()
    return None if row is None else int(row["credits_remaining"])


def due_fetches(conn: sqlite3.Connection, plan: FetchPlan, *, now: datetime) -> list[PlannedFetch]:
    """Planned fetches with `at <= now < deadline` that haven't run yet. A
    missed fetch is caught up on the next tick, as long as it's still useful,
    and runs exactly once (keyed by its deterministic planned time)."""
    done = {
        (r["sport_key"], r["kind"], r["planned_at"])
        for r in conn.execute("SELECT sport_key, kind, planned_at FROM planned_runs")
    }
    return [
        f
        for f in plan.fetches
        if f.at <= now < f.deadline and (f.sport_key, f.kind, to_iso(f.at)) not in done
    ]


def mark_ran(conn: sqlite3.Connection, fetch: PlannedFetch, *, now: datetime) -> None:
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO planned_runs VALUES (?,?,?,?)",
            (fetch.sport_key, fetch.kind, to_iso(fetch.at), to_iso(now)),
        )

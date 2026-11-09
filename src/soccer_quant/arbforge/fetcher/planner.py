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
    done: set[tuple[str, str, str]] | None = None,
    horizon: timedelta = timedelta(hours=48),
    closing_lead: timedelta | None = None,
    prematch_lead: timedelta = timedelta(hours=6),
    cluster_gap: timedelta = timedelta(minutes=45),
) -> FetchPlan:
    """`kickoffs` may include kickoffs that already happened today. Days and
    kickoff clusters are computed over *all* of a day's kickoffs, so a fetch's
    planned time (its run-once key) never shifts when an earlier kickoff of
    the same day passes. Fetches past their deadline, and those in `done`
    (`(sport, kind, iso planned time)` already run), are neither planned nor
    charged to the budget."""
    done = done or set()
    if closing_lead is None:
        closing_lead = timedelta(minutes=settings.closing_lead_minutes)
    cost = len(settings.markets) * settings.book_groups
    closing: list[PlannedFetch] = []
    prematch: list[PlannedFetch] = []
    for sport in settings.sports:
        relevant = sorted(k for k in kickoffs.get(sport, []) if k <= now + horizon)
        if not any(k > now for k in relevant):
            continue
        for day in sorted({k.date() for k in relevant}):
            todays = [k for k in relevant if k.date() == day]
            for start in _clusters(todays, cluster_gap):
                closing.append(PlannedFetch(start - closing_lead, sport, "closing", cost, start))
            first = todays[0]
            prematch.append(
                PlannedFetch(first - prematch_lead, sport, "prematch", cost, first - closing_lead)
            )

    def live(f: PlannedFetch) -> bool:
        return f.deadline > now and (f.sport_key, f.kind, to_iso(f.at)) not in done

    plan = FetchPlan()
    budget = None if credits_remaining is None else credits_remaining - settings.min_credits_reserve
    plan.budget = budget
    keep_closing = sorted(filter(live, closing), key=lambda f: f.at)
    keep_prematch = sorted(filter(live, prematch), key=lambda f: f.at)
    if budget is not None:
        while keep_prematch and cost * (len(keep_closing) + len(keep_prematch)) > budget:
            plan.dropped.append(keep_prematch.pop())
        while keep_closing and cost * len(keep_closing) > budget:
            plan.dropped.append(keep_closing.pop())
    plan.fetches = sorted([*keep_closing, *keep_prematch], key=lambda f: (f.at, f.sport_key))
    return plan


def done_keys(conn: sqlite3.Connection) -> set[tuple[str, str, str]]:
    return {
        (r["sport_key"], r["kind"], r["planned_at"])
        for r in conn.execute("SELECT sport_key, kind, planned_at FROM planned_runs")
    }


def kickoffs_from_db(conn: sqlite3.Connection, *, now: datetime) -> dict[str, list[datetime]]:
    out: dict[str, list[datetime]] = {}
    for r in conn.execute(
        # Include today's earlier kickoffs: they anchor stable fetch keys.
        "SELECT sport_key, commence_time FROM events WHERE commence_time > ?",
        (to_iso(now - timedelta(hours=24)),),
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
    done = done_keys(conn)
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


SETTLE_AFTER = timedelta(hours=2, minutes=30)
"""A match is normally final this long after kickoff."""
SCORES_LOOKBACK = timedelta(days=3)
"""The scores endpoint's `daysFrom` limit."""


MAX_SCORE_ATTEMPTS = 6
"""Scores calls per unresolved event before it's treated as stuck (postponed
or abandoned) and stops costing credits; `doctor` shows it as unsettled."""


def _unresolved(conn: sqlite3.Connection, now: datetime) -> list[tuple[str, str, datetime]]:
    return [
        (r["event_id"], r["sport_key"], from_iso(r["commence_time"]))
        for r in conn.execute(
            """SELECT DISTINCT e.event_id, e.sport_key, e.commence_time FROM paper_bets b
               JOIN events e ON e.event_id = b.event_id
               LEFT JOIN results r ON r.event_id = e.event_id
               WHERE r.event_id IS NULL AND e.commence_time < ? AND e.commence_time > ?
               ORDER BY e.sport_key, e.commence_time""",
            (to_iso(now - SETTLE_AFTER), to_iso(now - SCORES_LOOKBACK)),
        )
    ]


def _score_fetches(conn: sqlite3.Connection, now: datetime) -> dict[str, list[datetime]]:
    out: dict[str, list[datetime]] = {}
    for r in conn.execute(
        "SELECT sport_key, fetched_at FROM api_fetches WHERE endpoint = 'scores' "
        "AND fetched_at > ?",
        (to_iso(now - SCORES_LOOKBACK - SETTLE_AFTER),),
    ):
        out.setdefault(r["sport_key"], []).append(from_iso(r["fetched_at"]))
    return out


def stuck_events(conn: sqlite3.Connection, *, now: datetime) -> list[str]:
    """Unresolved flagged events whose sport's scores were already fetched
    `MAX_SCORE_ATTEMPTS` times since the match should have ended."""
    fetches = _score_fetches(conn, now)
    return [
        event_id
        for event_id, sport, kickoff in _unresolved(conn, now)
        if sum(t > kickoff + SETTLE_AFTER for t in fetches.get(sport, [])) >= MAX_SCORE_ATTEMPTS
    ]


def sports_needing_scores(
    conn: sqlite3.Connection, *, now: datetime, min_interval: timedelta = timedelta(hours=1)
) -> list[str]:
    """Sports worth a (2-credit) scores call now: some flagged event kicked off
    more than `SETTLE_AFTER` ago (within the endpoint's 3-day window), has no
    result yet and isn't stuck (review 4 #5: a never-completed match burned 2
    credits an hour for 3 days), and the sport's scores weren't fetched in
    `min_interval`."""
    fetches = _score_fetches(conn, now)
    stuck = set(stuck_events(conn, now=now))
    out: list[str] = []
    for event_id, sport, _kickoff in _unresolved(conn, now):
        if event_id in stuck or sport in out:
            continue
        if any(t > now - min_interval for t in fetches.get(sport, [])):
            continue
        out.append(sport)
    return out


EVENTS_REFRESH = timedelta(hours=6)
"""How often `tick` refreshes kickoffs from the free events endpoint."""


def sports_needing_events(
    conn: sqlite3.Connection, sports: tuple[str, ...], *, now: datetime
) -> list[str]:
    """Configured sports whose last events fetch is older than `EVENTS_REFRESH`
    (or never happened). Events cost no credits, but are still rate-limited."""
    recent = {
        r["sport_key"]
        for r in conn.execute(
            "SELECT DISTINCT sport_key FROM api_fetches WHERE endpoint = 'events' "
            "AND fetched_at > ?",
            (to_iso(now - EVENTS_REFRESH),),
        )
    }
    return [s for s in sports if s not in recent]

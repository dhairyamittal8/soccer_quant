"""`arbforge doctor`: what stands between this checkout and a real paper run.

Every check is local and read-only: no credits are spent, nothing is
written, and the API key's *value* is never read into output (only whether
one is set). `--network` additionally tries a plain GET of the two allowed
data hosts' front pages, without the key, to tell a blocked sandbox apart
from a missing key.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.db import SCHEMA_VERSION, from_iso, to_iso
from soccer_quant.arbforge.models.history import load_csvs

OK, WARN, FAIL = "ok", "warn", "FAIL"

NETWORK_HOSTS = ("https://api.the-odds-api.com/", "https://www.football-data.co.uk/")
"""Front pages only, never with the key (CLAUDE.md rule 7 hosts)."""

MIN_SEASONS = 3
"""Seasons per league the walk-forward needs (2 to train, 1+ to test)."""


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""


def _key(settings: ArbForgeSettings) -> Check:
    if settings.odds_api_key.get_secret_value():
        return Check("odds api key", OK, "set (value not shown)")
    return Check(
        "odds api key",
        FAIL,
        "SOCCER_QUANT_ARBFORGE__ODDS_API_KEY is empty",
        "put it in .env (gitignored); never commit or paste it",
    )


def open_readonly(path: Path) -> sqlite3.Connection | None:
    """The DB opened read-only (never created or migrated), or None if absent."""
    if str(path) == ":memory:":
        return None  # nothing persisted to inspect
    if not Path(path).exists():
        return None
    # as_uri() percent-escapes '#', '?' and '%' in the path (review 4 #7).
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _schema(conn: sqlite3.Connection | None) -> Check:
    if conn is None:
        return Check(
            "db schema", WARN, "no database yet", "any arbforge or fetcher command creates it"
        )
    try:
        row = conn.execute("SELECT version FROM schema_version").fetchone()
    except sqlite3.DatabaseError as exc:
        return Check("db schema", FAIL, f"unreadable: {exc}", "is this an ArbForge database?")
    version = None if row is None else row["version"]
    if version == SCHEMA_VERSION:
        has_view = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'view' AND name = 'effective_settlements'"
        ).fetchone()
        if not has_view:  # created on connect; doctor itself never writes
            return Check(
                "db schema",
                WARN,
                f"version {version}, but the effective_settlements view is missing",
                "any arbforge or fetcher command re-creates it",
            )
        return Check("db schema", OK, f"version {version}")
    return Check(
        "db schema",
        WARN if version is not None and version < SCHEMA_VERSION else FAIL,
        f"version {version} (expected {SCHEMA_VERSION})",
        "older: any arbforge command migrates it; newer or missing: wrong code or file",
    )


def _history(data_dir: Path) -> Check:
    paths = sorted(data_dir.glob("*.csv")) if data_dir.is_dir() else []
    if not paths:
        return Check(
            "history csvs",
            FAIL,
            f"no CSVs in {data_dir}",
            "download football-data.co.uk season files, e.g. mmz4281/2324/E0.csv",
        )
    loaded = load_csvs(paths)
    seasons: dict[str, set[int]] = {}
    for m in loaded.matches:
        seasons.setdefault(m.league, set()).add(m.season)
    thin = sorted(lg for lg, s in seasons.items() if len(s) < MIN_SEASONS)
    detail = ", ".join(f"{lg}:{len(s)}" for lg, s in sorted(seasons.items()))
    detail = f"{len(loaded.matches)} matches; seasons per league {detail}"
    if loaded.synthetic_rows:
        return Check(
            "history csvs",
            FAIL,
            f"{detail}; {loaded.synthetic_rows} SYNTHETIC rows",
            "remove synthetic-generator files from the data directory",
        )
    if thin:
        return Check(
            "history csvs", WARN, detail, f"need >= {MIN_SEASONS} seasons for {', '.join(thin)}"
        )
    return Check("history csvs", OK, detail)


def _fetches(conn: sqlite3.Connection, settings: ArbForgeSettings, now: datetime) -> list[Check]:
    row = conn.execute(
        """SELECT fetched_at, credits_remaining FROM api_fetches
           WHERE endpoint = 'odds' ORDER BY fetch_id DESC LIMIT 1"""
    ).fetchone()
    if row is None:
        return [Check("odds data", WARN, "no odds fetched yet", "fetcher events, then fetcher due")]
    age = now - from_iso(row["fetched_at"])
    stale = age > timedelta(minutes=settings.max_quote_age_minutes)
    checks = [
        Check(
            "odds data",
            WARN if stale else OK,
            f"last odds sweep {age.total_seconds() / 3600:.1f}h ago",
            "scan only sees quotes younger than max_quote_age_minutes" if stale else "",
        )
    ]
    latest = conn.execute(
        """SELECT credits_remaining FROM api_fetches WHERE credits_remaining IS NOT NULL
           ORDER BY fetch_id DESC LIMIT 1"""
    ).fetchone()
    if latest is not None:
        left = int(latest["credits_remaining"])
        low = left - settings.min_credits_reserve < settings.credits_per_sweep * 3
        checks.append(
            Check(
                "credits",
                WARN if low else OK,
                f"{left} remaining (reserve {settings.min_credits_reserve}, "
                f"~{settings.credits_per_sweep}/sweep)",
                (
                    (
                        "fewer than 3 sweeps above the reserve; after the monthly reset, run "
                        "`fetcher events` (free) to refresh the count, or paid calls stay refused"
                    )
                    if low
                    else ""
                ),
            )
        )
    return checks


def _gate(conn: sqlite3.Connection) -> Check:
    rows = conn.execute(
        """SELECT g.model_name, g.passed FROM model_gate_results g
           JOIN (SELECT model_name, MAX(gate_id) gid FROM model_gate_results
                 GROUP BY model_name) l ON l.gid = g.gate_id"""
    ).fetchall()
    if not rows:
        return Check(
            "trust gate",
            WARN,
            "no gate recorded: every flag is logged untrusted",
            "backtest --csv data/football_data/ --record",
        )
    passed = sorted(r["model_name"] for r in rows if r["passed"])
    if not passed:
        return Check("trust gate", WARN, f"{len(rows)} strategies recorded, none passed")
    return Check("trust gate", OK, f"passed: {', '.join(passed)}")


def _ledger(conn: sqlite3.Connection, now: datetime) -> Check:
    row = conn.execute(
        """SELECT COUNT(*) AS bets,
                  SUM(c.bet_id IS NULL AND e.commence_time < ?) AS no_close,
                  SUM(s.bet_id IS NULL AND e.commence_time < ?) AS unsettled
           FROM paper_bets b JOIN events e ON e.event_id = b.event_id
           LEFT JOIN bet_closing_lines c ON c.bet_id = b.bet_id
           LEFT JOIN effective_settlements s ON s.bet_id = b.bet_id""",
        (to_iso(now - timedelta(minutes=5)), to_iso(now - timedelta(hours=3))),
    ).fetchone()
    bets, no_close, unsettled = row["bets"], row["no_close"] or 0, row["unsettled"] or 0
    if not bets:
        return Check("paper ledger", WARN, "empty", "arbforge scan after an odds sweep")
    fixes = []
    if no_close:
        fixes.append("arbforge close")
    if unsettled:
        fixes.append("fetcher scores, then arbforge settle")
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'ux_paper_bets_flag'"
    ).fetchone():
        fixes.append(
            "ledger holds duplicate flags from overlapping runs (kept: append-only), so the "
            "uniqueness index couldn't be added; run scans only via the tick lock"
        )
    return Check(
        "paper ledger",
        WARN if fixes else OK,
        f"{bets} flags; {no_close} kicked off without a close; {unsettled} unsettled >3h after KO",
        "; ".join(fixes),
    )


def _network(probe: Callable[[str], int]) -> list[Check]:
    out = []
    for url in NETWORK_HOSTS:
        try:
            status = probe(url)
        except Exception as exc:
            out.append(
                Check(
                    f"network {url}",
                    FAIL,
                    type(exc).__name__,
                    "allow this host in the environment's network settings, or run locally",
                )
            )
            continue
        blocked = status in (403, 407)
        out.append(
            Check(
                f"network {url}",
                FAIL if blocked else OK,
                f"HTTP {status}",
                "proxy refused: allow this host, or run locally" if blocked else "",
            )
        )
    return out


def diagnose(
    conn: sqlite3.Connection | None,
    settings: ArbForgeSettings,
    *,
    now: datetime,
    data_dir: Path,
    probe: Callable[[str], int] | None = None,
    history: bool = True,
) -> list[Check]:
    """`conn` should be read-only (`open_readonly`); None means no DB yet.
    DB checks run only on a current-schema database. `history=False` skips
    parsing the CSVs (the dashboard refreshes every minute)."""
    schema = _schema(conn)
    checks = [_key(settings), schema]
    if history:
        checks.append(_history(data_dir))
    if conn is not None and schema.status == OK:
        checks += _fetches(conn, settings, now)
        checks += [_gate(conn), _ledger(conn, now)]
    if probe is not None:
        checks += _network(probe)
    return checks


def render(checks: list[Check]) -> str:
    lines = []
    for c in checks:
        lines.append(f"[{c.status:>4}] {c.name:<44} {c.detail}")
        if c.fix:
            lines.append(f"       -> {c.fix}")
    fails = sum(c.status == FAIL for c in checks)
    warns = sum(c.status == WARN for c in checks)
    lines.append(f"{fails} failing, {warns} warnings. Paper trading only; nothing is ever placed.")
    return "\n".join(lines)

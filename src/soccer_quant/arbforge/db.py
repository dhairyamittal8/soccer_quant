"""ArbForge's SQLite store: odds snapshots, results, and the paper ledger.

The stdlib `sqlite3` driver is used, with no ORM. The schema is small, and
SQLite is what the plan asked for: a single local file next to the
DuckDB/Parquet zones, not a replacement for them.

Conventions:

- Timestamps are ISO-8601 UTC strings (`...+00:00`), so they sort lexically.
- Prices and stakes are `Decimal`s stored as TEXT. They are never floats.
- The paper ledger is **append-only** (CLAUDE.md hard rule 2). `paper_bets`,
  `bet_closing_lines`, `bet_settlements` and `model_gate_results` have
  triggers that abort any UPDATE or DELETE. A closing line or a result is a
  new row in its own table, keyed by the bet id, rather than an edit to the
  bet.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA_VERSION = 3

_APPEND_ONLY_TABLES = (
    "paper_bets",
    "bet_closing_lines",
    "bet_settlements",
    "model_gate_results",
    "backtest_trials",
    "bet_settlement_corrections",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);

-- One row per Odds API call. The credit headers are stored for budgeting.
CREATE TABLE IF NOT EXISTS api_fetches (
    fetch_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    fetched_at        TEXT    NOT NULL,
    endpoint          TEXT    NOT NULL,
    sport_key         TEXT    NOT NULL,
    status_code       INTEGER NOT NULL,
    credits_used      INTEGER,
    credits_remaining INTEGER,
    credits_last      INTEGER,
    event_count       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS events (
    event_id      TEXT PRIMARY KEY,
    sport_key     TEXT NOT NULL,
    commence_time TEXT NOT NULL,
    home_team     TEXT NOT NULL,
    away_team     TEXT NOT NULL
);

-- point is '' for markets without a line (h2h), so it can sit in the
-- UNIQUE key (a NULL never compares equal in SQLite).
CREATE TABLE IF NOT EXISTS quotes (
    quote_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    fetch_id         INTEGER NOT NULL REFERENCES api_fetches(fetch_id),
    event_id         TEXT    NOT NULL REFERENCES events(event_id),
    bookmaker        TEXT    NOT NULL,
    market           TEXT    NOT NULL,
    outcome          TEXT    NOT NULL,
    point            TEXT    NOT NULL DEFAULT '',
    price            TEXT    NOT NULL,
    book_last_update TEXT    NOT NULL,
    fetched_at       TEXT    NOT NULL,
    -- price is in the key (schema v3): a book can change a price without
    -- bumping last_update, and that change must not be dropped as a dup.
    UNIQUE (event_id, bookmaker, market, outcome, point, book_last_update, price)
);
CREATE INDEX IF NOT EXISTS ix_quotes_event_market
    ON quotes (event_id, market, point, fetched_at);

-- Every time a fetch sees a quote, including an unchanged price that the
-- quotes table de-duplicates. Freshness, as-of and closing-line queries use
-- the *latest observation*, not the first sighting (schema v2).
CREATE TABLE IF NOT EXISTS quote_observations (
    quote_id   INTEGER NOT NULL REFERENCES quotes(quote_id),
    fetch_id   INTEGER NOT NULL REFERENCES api_fetches(fetch_id),
    fetched_at TEXT    NOT NULL,
    PRIMARY KEY (quote_id, fetch_id)
);
CREATE INDEX IF NOT EXISTS ix_quote_observations_time
    ON quote_observations (fetched_at);
CREATE TRIGGER IF NOT EXISTS trg_quotes_first_observation
    AFTER INSERT ON quotes BEGIN
    INSERT OR IGNORE INTO quote_observations (quote_id, fetch_id, fetched_at)
    VALUES (NEW.quote_id, NEW.fetch_id, NEW.fetched_at);
END;

CREATE TABLE IF NOT EXISTS results (
    event_id   TEXT PRIMARY KEY REFERENCES events(event_id),
    home_score INTEGER NOT NULL,
    away_score INTEGER NOT NULL,
    recorded_at TEXT   NOT NULL
);

-- Paper ledger. Append-only (see triggers below).
CREATE TABLE IF NOT EXISTS paper_bets (
    bet_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    flagged_at       TEXT NOT NULL,
    kind             TEXT NOT NULL CHECK (kind IN ('arb', 'ev')),
    group_id         TEXT NOT NULL,
    event_id         TEXT NOT NULL REFERENCES events(event_id),
    bookmaker        TEXT NOT NULL,
    market           TEXT NOT NULL,
    outcome          TEXT NOT NULL,
    point            TEXT NOT NULL DEFAULT '',
    price            TEXT NOT NULL,
    stake            TEXT NOT NULL,
    fair_probability REAL NOT NULL,
    expected_value   REAL NOT NULL,
    probability_source TEXT NOT NULL,
    trusted          INTEGER NOT NULL CHECK (trusted IN (0, 1)),
    reason           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_paper_bets_event ON paper_bets (event_id);

CREATE TABLE IF NOT EXISTS bet_closing_lines (
    bet_id        INTEGER PRIMARY KEY REFERENCES paper_bets(bet_id),
    closing_price TEXT NOT NULL,
    closing_fair_probability REAL,
    captured_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bet_settlements (
    bet_id     INTEGER PRIMARY KEY REFERENCES paper_bets(bet_id),
    result     TEXT NOT NULL CHECK (result IN ('win', 'loss', 'push', 'void')),
    pnl        TEXT NOT NULL,
    settled_at TEXT NOT NULL
);

-- Corrections are new rows (CLAUDE.md rule 2): a wrong settlement (for
-- example a cup tie scored after extra time) is never edited; a correction
-- row supersedes it. Readers use `effective_settlements`.
CREATE TABLE IF NOT EXISTS bet_settlement_corrections (
    correction_id INTEGER PRIMARY KEY AUTOINCREMENT,
    bet_id        INTEGER NOT NULL REFERENCES bet_settlements(bet_id),
    result        TEXT NOT NULL CHECK (result IN ('win', 'loss', 'push', 'void')),
    pnl           TEXT NOT NULL,
    reason        TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    corrected_at  TEXT NOT NULL
);

-- Planned fetches already executed (so a cron-driven `due` runs each once).
CREATE TABLE IF NOT EXISTS planned_runs (
    sport_key  TEXT NOT NULL,
    kind       TEXT NOT NULL,
    planned_at TEXT NOT NULL,
    ran_at     TEXT NOT NULL,
    PRIMARY KEY (sport_key, kind, planned_at)
);

-- Every strategy evaluated by a non-synthetic backtest run, recorded or not.
-- The gate's Bonferroni count includes every distinct (strategy, code)
-- version tried before, so re-running until something passes doesn't work.
CREATE TABLE IF NOT EXISTS backtest_trials (
    trial_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at           TEXT NOT NULL,
    strategy         TEXT NOT NULL,
    code_fingerprint TEXT NOT NULL,
    data_fingerprint TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_gate_results (
    gate_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    evaluated_at TEXT NOT NULL,
    model_name   TEXT NOT NULL,
    passed       INTEGER NOT NULL CHECK (passed IN (0, 1)),
    report_json  TEXT NOT NULL
);
"""


def _append_only_triggers() -> str:
    statements = []
    for table in _APPEND_ONLY_TABLES:
        for action in ("UPDATE", "DELETE"):
            statements.append(
                f"CREATE TRIGGER IF NOT EXISTS trg_{table}_no_{action.lower()} "
                f"BEFORE {action} ON {table} BEGIN "
                f"SELECT RAISE(ABORT, '{table} is append-only'); END;"
            )
    return "\n".join(statements)


def utc_now() -> datetime:
    return datetime.now(UTC)


def to_iso(value: datetime) -> str:
    """Render an aware datetime as an ISO-8601 UTC string."""
    if value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC).isoformat()


def from_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"timestamp without timezone: {value!r}")
    return parsed.astimezone(UTC)


def connect(path: Path | str) -> sqlite3.Connection:
    """Open (creating if needed) and migrate an ArbForge database.

    `":memory:"` works for tests.
    """
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn)
    return conn


_QUOTES_V3 = (
    _SCHEMA[_SCHEMA.index("CREATE TABLE IF NOT EXISTS quotes (") :].split(");", 1)[0] + ");"
)


def _rebuild_quotes_v3(conn: sqlite3.Connection) -> None:
    """v2 -> v3: add `price` to the quotes UNIQUE key. SQLite can't alter a
    constraint, so the table is rebuilt with every row (and quote_id) kept."""
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(
            "BEGIN;\n"
            + _QUOTES_V3.replace("IF NOT EXISTS quotes (", "quotes_v3 (")
            + """
            INSERT INTO quotes_v3 SELECT quote_id, fetch_id, event_id, bookmaker, market,
                outcome, point, price, book_last_update, fetched_at FROM quotes;
            DROP TABLE quotes;
            ALTER TABLE quotes_v3 RENAME TO quotes;
            UPDATE schema_version SET version = 3;
            COMMIT;"""
        )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_SCHEMA + _append_only_triggers())  # index + trigger on new table


_VIEW_SQL = """CREATE VIEW effective_settlements AS
SELECT s.bet_id,
       COALESCE(c.result, s.result) AS result,
       COALESCE(c.pnl, s.pnl)       AS pnl,
       s.settled_at                 AS settled_at,
       c.corrected_at               AS corrected_at,
       c.reason                     AS correction_reason,
       s.result                     AS original_result
FROM bet_settlements s
LEFT JOIN bet_settlement_corrections c
  ON c.correction_id = (SELECT MAX(correction_id) FROM bet_settlement_corrections x
                        WHERE x.bet_id = s.bet_id)"""
"""The settlement in force: the latest correction if any, else the original.
`settled_at` stays the original time so the equity curve keeps its order."""


def _ensure_view(conn: sqlite3.Connection) -> None:
    """(Re)create `effective_settlements` only when its stored SQL differs,
    under a write lock, so concurrent connects never drop it from under each
    other (review 4 #2: DROP+CREATE on every connect raced)."""

    def current() -> str | None:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'view' AND name = 'effective_settlements'"
        ).fetchone()
        return None if row is None else " ".join(str(row[0]).split())

    wanted = " ".join(_VIEW_SQL.split())
    if current() == wanted:
        return
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        if current() != wanted:  # another connection may have done it meanwhile
            conn.execute("DROP VIEW IF EXISTS effective_settlements")
            conn.execute(_VIEW_SQL)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _ensure_flag_unique_index(conn: sqlite3.Connection) -> None:
    """One ledger row per (kind, group, book, outcome), enforced by SQLite so
    two overlapping scans can't both log a flag (review 4 #3). A ledger that
    already holds such a duplicate can't be cleaned (append-only), so the
    index is skipped there and `arbforge doctor` says so."""
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'ux_paper_bets_flag'"
    ).fetchone():
        return
    try:
        with conn:
            conn.execute(
                "CREATE UNIQUE INDEX ux_paper_bets_flag "
                "ON paper_bets (kind, group_id, bookmaker, outcome)"
            )
    except sqlite3.IntegrityError:
        pass


def migrate(conn: sqlite3.Connection) -> None:
    """Create the schema if absent, and upgrade older versions. Idempotent."""
    with conn:
        conn.executescript(_SCHEMA + _append_only_triggers())
        row = conn.execute("SELECT version FROM schema_version").fetchone()
        if row is None:
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
            row = {"version": SCHEMA_VERSION}
        version = int(row["version"])
        if version == 1:
            # v1 -> v2: backfill one observation per existing quote (its first sighting).
            conn.execute(
                """INSERT OR IGNORE INTO quote_observations (quote_id, fetch_id, fetched_at)
                   SELECT quote_id, fetch_id, fetched_at FROM quotes"""
            )
            conn.execute("UPDATE schema_version SET version = 2")
            version = 2
        elif version not in (2, SCHEMA_VERSION):
            raise RuntimeError(f"database schema version {version} != expected {SCHEMA_VERSION}")
    if version == 2:
        _rebuild_quotes_v3(conn)
    _ensure_view(conn)
    _ensure_flag_unique_index(conn)


def dump_sql(conn: sqlite3.Connection) -> str:
    """The whole database as SQL text (tables, rows, indexes, triggers,
    views): diff-friendly, so a ledger kept in git grows by its changes."""
    return "\n".join(conn.iterdump()) + "\n"


def restore_sql(path: Path | str, sql: str) -> None:
    """Rebuild a database file from `dump_sql` output. Refuses to touch an
    existing file: the ledger is append-only, so a restore never overwrites."""
    target = Path(path)
    if target.exists():
        raise FileExistsError(f"{target} exists; refusing to overwrite a ledger")
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target))
    try:
        conn.executescript(sql)
    finally:
        conn.close()
    connect(target).close()  # migrate to the current schema


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Commit on success and roll back on error."""
    with conn:
        yield conn

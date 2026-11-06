"""Persistent trial ledger for the gate's multiple-testing correction.

Bonferroni within one run isn't enough: running the backtest twenty times
with tweaked models and recording the one that passed is the same data
mining. Every non-synthetic run logs each strategy it evaluates, with a
fingerprint of the model code, to the append-only `backtest_trials` table.
The next run's trial count is its own strategies plus every *distinct*
(strategy, code) version evaluated before that isn't being re-run
unchanged. Re-running identical code on the same strategies adds nothing;
editing a model, or trying a new one, is a new trial forever.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from soccer_quant.arbforge.db import to_iso
from soccer_quant.arbforge.models import cache

_ARBFORGE = Path(__file__).resolve().parents[1]


def strategy_code_fingerprint() -> str:
    """Model code (as in the prediction cache key) plus the replay, gate and
    sizing code: changing how a strategy bets is also a new trial."""
    h = hashlib.sha256(cache.code_fingerprint().encode())
    for root in (_ARBFORGE / "backtest", _ARBFORGE / "sizing"):
        for path in sorted(root.rglob("*.py")):
            h.update(path.name.encode())
            h.update(path.read_bytes())
    return h.hexdigest()[:32]


def prior_trials(conn: sqlite3.Connection, strategies: Sequence[str], code: str) -> int:
    """Distinct earlier (strategy, code) versions, excluding the versions this
    run re-evaluates unchanged (those are counted once, as this run's own)."""
    current = {(s, code) for s in strategies}
    rows = conn.execute(
        "SELECT DISTINCT strategy, code_fingerprint FROM backtest_trials"
    ).fetchall()
    return sum((r["strategy"], r["code_fingerprint"]) not in current for r in rows)


def log_trials(
    conn: sqlite3.Connection,
    strategies: Sequence[str],
    *,
    code: str,
    data: str,
    now: datetime,
) -> None:
    with conn:
        conn.executemany(
            """INSERT INTO backtest_trials (run_at, strategy, code_fingerprint, data_fingerprint)
               VALUES (?,?,?,?)""",
            [(to_iso(now), s, code, data) for s in strategies],
        )

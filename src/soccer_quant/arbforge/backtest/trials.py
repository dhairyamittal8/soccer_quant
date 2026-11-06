"""Persistent trial ledger for the gate's multiple-testing correction.

Bonferroni within one run isn't enough: running the backtest twenty times
with tweaked models and recording the one that passed is the same data
mining. Every non-synthetic run logs each strategy it evaluates, with a
fingerprint of the model code, to the append-only `backtest_trials` table.
The next run's trial count is its own strategies plus every *distinct*
(strategy, code+settings, data) version evaluated before that isn't being
re-run unchanged. Re-running identically adds nothing; editing a model,
tuning a setting, or trying another data subset is a new trial forever.
Only `--synthetic` runs are exempt; CSVs mixing synthetic-marked and real
rows are refused.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.db import to_iso
from soccer_quant.arbforge.models import cache

_ARBFORGE = Path(__file__).resolve().parents[1]


_TRIAL_FILES = ("config.py", "oddsmath.py")
_UNTRACKED_SETTINGS = frozenset({"odds_api_key", "db_path"})


def strategy_code_fingerprint(
    settings: ArbForgeSettings | None = None, **run_options: object
) -> str:
    """Everything that changes how a strategy bets is part of its identity:
    model code (as in the prediction cache key), the replay, gate and sizing
    code, `config.py` and `oddsmath.py`, every settings value (`min_ev`,
    Kelly fraction, caps, books... but not the key or DB path), and the
    run's options (folds, min bets). Tuning any of them through `.env` or
    flags is a new trial (review 3 #3)."""
    h = hashlib.sha256(cache.code_fingerprint().encode())
    paths = [_ARBFORGE / name for name in _TRIAL_FILES]
    for root in (_ARBFORGE / "backtest", _ARBFORGE / "sizing"):
        paths += sorted(root.rglob("*.py"))
    for path in paths:
        h.update(path.name.encode())
        h.update(path.read_bytes())
    if settings is not None:
        values = settings.model_dump(mode="json", exclude=set(_UNTRACKED_SETTINGS))
        h.update(json.dumps(values, sort_keys=True, default=str).encode())
    h.update(json.dumps(run_options, sort_keys=True, default=str).encode())
    return h.hexdigest()[:32]


def prior_trials(
    conn: sqlite3.Connection, strategies: Sequence[str], code: str, data: str = ""
) -> int:
    """Distinct earlier (strategy, code, data) versions, excluding the ones
    this run re-evaluates unchanged (those count once, as this run's own).
    A different league or season subset is a different trial too."""
    current = {(s, code, data) for s in strategies}
    rows = conn.execute(
        "SELECT DISTINCT strategy, code_fingerprint, data_fingerprint FROM backtest_trials"
    ).fetchall()
    return sum(
        (r["strategy"], r["code_fingerprint"], r["data_fingerprint"]) not in current for r in rows
    )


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

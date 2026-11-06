"""On-disk cache of walk-forward predictions (JSON, never pickle).

The key hashes the input matches (results, odds, kickoffs), the model
names, the fold settings, and the **source code** of every module under
`arbforge/models`, the scanner, the repo's `models`, `pricing`, `core`,
`integrations` and `data/feature_store` packages, plus the versions of the
numerical libraries. Editing a model, feature, or the runner, or upgrading
LightGBM/SciPy, changes the key, so a stale cache can't be served.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from pathlib import Path

from soccer_quant.arbforge.models.history import HistoricalMatch
from soccer_quant.arbforge.models.walkforward import EvalRow, WalkForwardResult

_SRC = Path(__file__).resolve().parents[2]  # .../soccer_quant
_CODE_DIRS = (
    _SRC / "arbforge" / "models",
    _SRC / "arbforge" / "scanner",  # shin_devig lives here
    _SRC / "models",
    _SRC / "pricing",
    _SRC / "integrations",
    _SRC / "core",
    _SRC / "data" / "feature_store",
)
_LIBRARIES = ("numpy", "scipy", "lightgbm", "scikit-learn", "pandas", "sports-betting")
"""Library versions are in the key: an upgrade can change predictions."""


def _library_versions() -> list[tuple[str, str | None]]:
    from importlib.metadata import PackageNotFoundError, version

    out: list[tuple[str, str | None]] = []
    for name in _LIBRARIES:
        try:
            out.append((name, version(name)))
        except PackageNotFoundError:
            out.append((name, None))
    return out


def _code_fingerprint() -> str:
    h = hashlib.sha256()
    for root in _CODE_DIRS:
        for path in sorted(root.rglob("*.py")):
            h.update(str(path.relative_to(_SRC)).encode())
            h.update(path.read_bytes())
    h.update(json.dumps(_library_versions()).encode())
    return h.hexdigest()


def code_fingerprint() -> str:
    return _code_fingerprint()


def data_fingerprint(matches: Sequence[HistoricalMatch]) -> str:
    return _data_fingerprint(matches)


def _data_fingerprint(matches: Sequence[HistoricalMatch]) -> str:
    h = hashlib.sha256()
    for m in sorted(matches, key=lambda m: (m.kickoff, m.match_id)):
        h.update(
            json.dumps(
                [
                    m.match_id,
                    m.season,
                    m.kickoff.isoformat(),
                    m.home_goals,
                    m.away_goals,
                    {k: [str(p) for p in v] for k, v in sorted(m.pre_1x2.items())},
                    {k: [str(p) for p in v] for k, v in sorted(m.close_1x2.items())},
                    {k: [str(p) for p in v] for k, v in sorted(m.pre_ou25.items())},
                    {k: [str(p) for p in v] for k, v in sorted(m.close_ou25.items())},
                ]
            ).encode()
        )
    return h.hexdigest()


def cache_key(
    matches: Sequence[HistoricalMatch], names: Sequence[str], min_train_seasons: int
) -> str:
    h = hashlib.sha256()
    h.update(_data_fingerprint(matches).encode())
    h.update(json.dumps([list(names), min_train_seasons]).encode())
    h.update(_code_fingerprint().encode())
    return h.hexdigest()[:32]


def cached_walk_forward(
    cache_dir: Path | None,
    matches: Sequence[HistoricalMatch],
    names: Sequence[str],
    min_train_seasons: int,
    compute: Callable[[], WalkForwardResult],
) -> tuple[WalkForwardResult, bool]:
    """(result, hit). With `cache_dir=None` this always computes."""
    if cache_dir is None:
        return compute(), False
    path = cache_dir / f"wf-{cache_key(matches, names, min_train_seasons)}.json"
    by_id = {m.match_id: m for m in matches}
    if path.exists():
        data = json.loads(path.read_text())
        result = WalkForwardResult(
            rows=[
                EvalRow(
                    match=by_id[r["match_id"]],
                    fold=int(r["fold"]),
                    probs={k: (v[0], v[1], v[2]) for k, v in r["probs"].items()},
                )
                for r in data["rows"]
            ],
            folds=[int(f) for f in data["folds"]],
            excluded_rows=int(data["excluded_rows"]),
            model_names=tuple(data["model_names"]),
        )
        return result, True
    result = compute()
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            {
                "rows": [
                    {
                        "match_id": r.match.match_id,
                        "fold": r.fold,
                        "probs": {k: list(v) for k, v in r.probs.items()},
                    }
                    for r in result.rows
                ],
                "folds": result.folds,
                "excluded_rows": result.excluded_rows,
                "model_names": list(result.model_names),
            }
        )
    )
    tmp.replace(path)
    return result, False

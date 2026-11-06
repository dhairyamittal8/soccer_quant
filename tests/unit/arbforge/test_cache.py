from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path

import pytest

from soccer_quant.arbforge.models import (
    HistoricalMatch,
    default_predictors,
    load_csvs,
    run_walk_forward,
)
from soccer_quant.arbforge.models import cache as cache_mod
from soccer_quant.arbforge.models.cache import cache_key, cached_walk_forward
from soccer_quant.arbforge.models.synthetic import write_league
from soccer_quant.arbforge.models.walkforward import WalkForwardResult


@pytest.fixture(scope="module")
def matches(tmp_path_factory: pytest.TempPathFactory) -> list[HistoricalMatch]:
    d = tmp_path_factory.mktemp("cache")
    return load_csvs([write_league(d / "E0.csv", seasons=3, teams=10, seed=44)]).matches


def compute(ms: list[HistoricalMatch]) -> tuple[Callable[[], WalkForwardResult], list[int]]:
    calls: list[int] = []

    def run() -> WalkForwardResult:
        calls.append(1)
        return run_walk_forward(
            ms, default_predictors(ms, ["constant", "market"]), min_train_seasons=1
        )

    return run, calls


def test_hit_returns_identical_rows(matches: list[HistoricalMatch], tmp_path: Path) -> None:
    run, calls = compute(matches)
    first, hit1 = cached_walk_forward(tmp_path, matches, ["constant", "market"], 1, run)
    second, hit2 = cached_walk_forward(tmp_path, matches, ["constant", "market"], 1, run)
    assert (hit1, hit2) == (False, True)
    assert len(calls) == 1
    assert [(r.match.match_id, r.fold, r.probs) for r in first.rows] == [
        (r.match.match_id, r.fold, {k: tuple(v) for k, v in r.probs.items()}) for r in second.rows
    ]
    assert second.folds == first.folds
    assert second.model_names == first.model_names
    assert list(tmp_path.glob("*.json"))
    assert not list(tmp_path.glob("*.tmp"))


def test_no_cache_dir_always_computes(matches: list[HistoricalMatch]) -> None:
    run, calls = compute(matches)
    cached_walk_forward(None, matches, ["constant"], 1, run)
    cached_walk_forward(None, matches, ["constant"], 1, run)
    assert len(calls) == 2


def test_key_changes_with_data_names_settings_and_code(
    matches: list[HistoricalMatch], monkeypatch: pytest.MonkeyPatch
) -> None:
    base = cache_key(matches, ["elo"], 2)
    changed = [dataclasses.replace(matches[0], home_goals=matches[0].home_goals + 1), *matches[1:]]
    assert cache_key(changed, ["elo"], 2) != base
    assert cache_key(matches, ["elo", "poisson"], 2) != base
    assert cache_key(matches, ["elo"], 3) != base
    monkeypatch.setattr(cache_mod, "_code_fingerprint", lambda: "edited-model-code")
    assert cache_key(matches, ["elo"], 2) != base


def test_library_versions_are_part_of_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from soccer_quant.arbforge.models import cache

    before = cache._code_fingerprint()
    monkeypatch.setattr(cache, "_library_versions", lambda: [("lightgbm", "999.0")])
    assert cache._code_fingerprint() != before

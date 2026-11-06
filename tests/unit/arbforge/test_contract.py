from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from soccer_quant.arbforge.fetcher.__main__ import main
from soccer_quant.arbforge.fetcher.contract import check_odds, check_scores

from .conftest import FakeHttp


def test_scores_fixture_matches_contract(scores_payload: list[dict[str, Any]]) -> None:
    assert check_scores(scores_payload) == []


def test_odds_fixture_problems_are_exactly_the_planted_ones(
    odds_payload: list[dict[str, Any]]
) -> None:
    """The odds fixture deliberately contains a bad price, a price == 1.0 and an
    event without commence_time; the contract must report those and nothing else."""
    problems = check_odds(odds_payload)
    assert any("price" in p for p in problems)
    assert any("commence_time" in p for p in problems)
    clean = [e for e in copy.deepcopy(odds_payload) if "commence_time" in e]
    clean[0]["bookmakers"] = [b for b in clean[0]["bookmakers"] if b["key"] != "betmgm"]
    assert check_odds(clean) == []


def test_drift_is_reported(odds_payload: list[dict[str, Any]]) -> None:
    drifted = copy.deepcopy(odds_payload[:1])
    drifted[0]["bookmakers"][0]["markets"][0]["outcomes"][0].pop("name")
    assert any("name" in p for p in check_odds(drifted))
    assert check_odds({"not": "a list"})


def test_record_writes_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    odds_payload: list[dict[str, Any]],
) -> None:
    clean = [e for e in copy.deepcopy(odds_payload) if "commence_time" in e]
    clean[0]["bookmakers"] = [b for b in clean[0]["bookmakers"] if b["key"] != "betmgm"]
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", "secret-key-123")
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__SPORTS", '["soccer_epl"]')
    out = tmp_path / "fx"
    assert main(["record", "--fixture-dir", str(out)], http=FakeHttp([(200, clean, 400)])) == 0
    written = (out / "recorded_odds_soccer_epl.json").read_text()
    assert "secret-key-123" not in written
    assert "contract_problems=0" in capsys.readouterr().out


def test_record_refuses_payload_containing_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__ODDS_API_KEY", "secret-key-123")
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__DB_PATH", str(tmp_path / "af.sqlite3"))
    monkeypatch.setenv("SOCCER_QUANT_ARBFORGE__SPORTS", '["soccer_epl"]')
    leaky = [{"id": "secret-key-123"}]
    assert (
        main(["record", "--fixture-dir", str(tmp_path / "fx")], http=FakeHttp([(200, leaky, 400)]))
        == 2
    )
    assert not (tmp_path / "fx" / "recorded_odds_soccer_epl.json").exists()

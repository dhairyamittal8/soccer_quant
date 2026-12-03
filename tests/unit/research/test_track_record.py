"""Tests for soccer_quant.research.track_record."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from soccer_quant.research import track_record as tr


def _write_board(track: Path, published: str, rows: list[dict[str, object]]) -> None:
    folder = track / published
    folder.mkdir(parents=True)
    pd.DataFrame(rows).to_csv(folder / "value_bets.csv", index=False)


def _pick(selection: str, price: float, **extra: object) -> dict[str, object]:
    return {
        "date": "2026-12-06",
        "league": "E0",
        "home": "Arsenal",
        "away": "Chelsea",
        "selection": selection,
        "price": price,
        "book": "WH",
        "p_model": 0.5,
        "stake": 10.0,
        **extra,
    }


def _results() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "league": ["E0"],
            "home": ["Arsenal"],
            "away": ["Chelsea"],
            "date": [pd.Timestamp("2026-12-06")],
            "result": ["H"],
            "p_bfe_close_H": [0.52],
            "p_bfe_close_D": [0.26],
            "p_bfe_close_A": [0.22],
        }
    )


def test_picks_on_two_boards_count_once_at_the_first_price(tmp_path: Path) -> None:
    _write_board(tmp_path, "2026-12-01", [_pick("H", 2.20)])
    _write_board(tmp_path, "2026-12-04", [_pick("H", 2.10)])
    (tmp_path / "2026-12-05").mkdir()
    (tmp_path / "2026-12-05" / "value_bets.csv").write_text("")
    picks = tr.load_picks(tmp_path)
    assert len(picks) == 1
    assert picks["price"].iloc[0] == 2.20
    assert picks["published"].iloc[0] == "2026-12-01"


def test_grading_a_winner_and_a_pending_pick(tmp_path: Path) -> None:
    _write_board(tmp_path, "2026-12-04", [_pick("H", 2.20), _pick("A", 4.5, home="Leeds")])
    graded = tr.grade(tr.load_picks(tmp_path), _results())
    settled = graded[graded["home"] == "Arsenal"].iloc[0]
    assert settled["won"] == 1.0
    assert settled["profit"] == pytest.approx(1.20)
    assert settled["kelly_profit"] == pytest.approx(12.0)
    assert settled["clv"] == pytest.approx(2.20 * 0.52 - 1)
    assert np.isnan(graded[graded["home"] == "Leeds"]["won"].iloc[0])

    card = tr.summarize(graded)
    assert (card.picks, card.settled, card.pending) == (2, 1, 1)
    assert card.beat_close == 1.0
    markdown = tr.render(graded, "2026-12-08")
    assert "| 2 | 1 | 1 |" in markdown
    assert "pending" in markdown


def test_no_picks_renders_an_empty_scorecard(tmp_path: Path) -> None:
    graded = tr.grade(tr.load_picks(tmp_path), pd.DataFrame())
    assert "No value bets published yet" in tr.render(graded, "2026-12-03")


def test_main_writes_the_scorecard(tmp_path: Path) -> None:
    track = tmp_path / "track-record"
    _write_board(track, "2026-12-04", [_pick("D", 3.6)])
    assert tr.main(["--track-dir", str(track), "--data-dir", str(tmp_path / "none")]) == 0
    assert "| 1 | 0 | 1 |" in (track / "SCORECARD.md").read_text()

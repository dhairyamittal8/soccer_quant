"""Grade the live track record: every value bet the board ever published.

`.github/workflows/live-board.yml` archives each live board in
`track-record/<date>/` *before* kickoff. This module joins those archived
picks with the results and closing prices football-data.co.uk publishes after
the matches, and writes `track-record/SCORECARD.md`:

- **Closing-line value** against Betfair Exchange's de-vigged closing price:
  did we get a better price than the sharp market settled on?
- **Flat-stake profit** (1 unit per bet) and **Kelly profit** (the stake the
  board actually recommended).

A pick that appears on more than one board (a fixture listed on both a
Tuesday and a Friday board) counts once, at the first price published,
because that is the price a follower of the board would have taken.

`python -m soccer_quant.research.track_record`
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from soccer_quant.core.exceptions import DomainError
from soccer_quant.research import football_data

BET_KEY = ("league", "home", "away", "date", "selection")


def load_picks(track_dir: Path) -> pd.DataFrame:
    """Every archived value bet, earliest publication first, de-duplicated."""
    frames = []
    for path in sorted(track_dir.glob("*/value_bets.csv")):
        try:
            frame = pd.read_csv(path)
        except pd.errors.EmptyDataError:
            continue
        if frame.empty or "selection" not in frame:
            continue
        frame["published"] = path.parent.name
        frames.append(frame)
    if not frames:
        return pd.DataFrame()
    picks = pd.concat(frames, ignore_index=True)
    picks["date"] = pd.to_datetime(picks["date"]).dt.normalize()
    picks = picks.sort_values("published", kind="stable")
    keep = [c for c in (*BET_KEY, "price", "book", "p_model", "stake", "published") if c in picks]
    return picks.drop_duplicates(subset=list(BET_KEY), keep="first")[keep].reset_index(drop=True)


def _results(data_dir: Path, seasons: list[int]) -> pd.DataFrame:
    codes = [league.code for league in football_data.LEAGUES]
    try:
        return football_data.load_matches(data_dir, codes, seasons)
    except DomainError:  # no season files yet: nothing to grade
        return pd.DataFrame()


def grade(picks: pd.DataFrame, results: pd.DataFrame) -> pd.DataFrame:
    """One row per pick: settled or pending, and if settled its outcome,
    flat and Kelly profit, and CLV against Betfair's closing price."""
    if picks.empty:
        return picks
    graded = picks.copy()
    for column in ("result", "p_close", "won", "profit", "kelly_profit", "clv"):
        graded[column] = np.nan
    graded["result"] = graded["result"].astype(object)
    if results.empty:
        return graded
    index = {
        (lg, h, a): i
        for i, (lg, h, a) in enumerate(
            zip(results["league"], results["home"], results["away"], strict=True)
        )
    }
    dates = pd.to_datetime(results["date"]).to_numpy()
    pick_dates = pd.to_datetime(graded["date"]).to_numpy()
    prices = graded["price"].to_numpy(dtype=float)
    stakes = graded["stake"].to_numpy(dtype=float) if "stake" in graded else np.zeros(len(graded))
    for position, row in enumerate(graded.index):
        key = (graded.at[row, "league"], graded.at[row, "home"], graded.at[row, "away"])
        i = index.get(key)
        if i is None or abs(dates[i] - pick_dates[position]) > np.timedelta64(3, "D"):
            continue
        match = results.iloc[i]
        selection = str(graded.at[row, "selection"])
        price = float(prices[position])
        won = match["result"] == selection
        p_close = float(match[f"p_bfe_close_{selection}"])
        graded.at[row, "result"] = match["result"]
        graded.at[row, "won"] = float(won)
        graded.at[row, "profit"] = price - 1.0 if won else -1.0
        stake = float(stakes[position])
        graded.at[row, "kelly_profit"] = stake * (price - 1.0) if won else -stake
        graded.at[row, "p_close"] = p_close
        graded.at[row, "clv"] = price * p_close - 1.0 if np.isfinite(p_close) else np.nan
    return graded


@dataclass(frozen=True, slots=True)
class Scorecard:
    picks: int
    settled: int
    pending: int
    mean_clv: float
    beat_close: float
    flat_profit: float
    flat_roi: float
    kelly_profit: float


def summarize(graded: pd.DataFrame) -> Scorecard:
    if graded.empty:
        return Scorecard(0, 0, 0, np.nan, np.nan, 0.0, np.nan, 0.0)
    settled = graded[graded["won"].notna()]
    with_clv = settled[settled["clv"].notna()]
    return Scorecard(
        picks=len(graded),
        settled=len(settled),
        pending=len(graded) - len(settled),
        mean_clv=float(with_clv["clv"].mean()) if len(with_clv) else np.nan,
        beat_close=float((with_clv["clv"] > 0).mean()) if len(with_clv) else np.nan,
        flat_profit=float(settled["profit"].sum()),
        flat_roi=float(settled["profit"].mean()) if len(settled) else np.nan,
        kelly_profit=float(settled["kelly_profit"].sum()),
    )


def _pct(value: float, fmt: str = "+.1%") -> str:
    return "—" if not np.isfinite(value) else format(value, fmt)


def render(graded: pd.DataFrame, as_of: str) -> str:
    card = summarize(graded)
    lines = [
        "# Live track record: scorecard",
        "",
        f"_Updated {as_of} by `python -m soccer_quant.research.track_record`. Every pick the live_",
        "_board published before kickoff, graded against the result and Betfair Exchange's_",
        "_closing price. Picks on more than one board count once, at the first price._",
        "",
        "| Picks | Settled | Pending | Mean CLV | Beat the close | Flat profit | Flat ROI "
        "| Kelly P&L (on 1,000) |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
        f"| {card.picks} | {card.settled} | {card.pending} | {_pct(card.mean_clv)} | "
        f"{_pct(card.beat_close, '.0%')} | {card.flat_profit:+.2f}u | {_pct(card.flat_roi)} | "
        f"{card.kelly_profit:+.2f} |",
        "",
    ]
    if card.picks == 0:
        lines.append(
            "No value bets published yet. The rule is strict, so weeks with none are normal."
        )
        return "\n".join(lines) + "\n"
    lines += [
        "| Published | Match date | Match | Pick | Price | Book | Fair p | Result | CLV | Profit |",
        "|:---|:---|:---|:---|---:|:---|---:|:---|---:|---:|",
    ]
    for _, row in graded.sort_values(["date", "league"]).iterrows():
        pick = {"H": row["home"], "A": row["away"], "D": "Draw"}[str(row["selection"])]
        settled = pd.notna(row["won"])
        lines.append(
            f"| {row['published']} | {pd.Timestamp(row['date']).date()} | "
            f"{row['home']} v {row['away']} | {pick} | {float(row['price']):.2f} | {row['book']} | "
            f"{float(row['p_model']):.0%} | {row['result'] if settled else 'pending'} | "
            f"{_pct(float(row['clv']), '+.1%') if settled else '—'} | "
            f"{f'{float(row['profit']):+.2f}' if settled else '—'} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m soccer_quant.research.track_record")
    parser.add_argument("--track-dir", type=Path, default=Path("track-record"))
    parser.add_argument("--data-dir", type=Path, default=Path("data/football_data"))
    args = parser.parse_args(argv)
    picks = load_picks(args.track_dir)
    seasons = []
    if not picks.empty:
        first = pd.Timestamp(picks["date"].min())
        last = pd.Timestamp(picks["date"].max())
        start = first.year if first.month >= 7 else first.year - 1
        end = last.year if last.month >= 7 else last.year - 1
        seasons = list(range(start, end + 1))
    graded = grade(picks, _results(args.data_dir, seasons) if seasons else pd.DataFrame())
    as_of = pd.Timestamp.now(tz="UTC").date().isoformat()
    (args.track_dir / "SCORECARD.md").write_text(render(graded, as_of))
    card = summarize(graded)
    print(
        f"{card.picks} picks, {card.settled} settled, mean CLV {_pct(card.mean_clv)}, "
        f"flat profit {card.flat_profit:+.2f}u"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

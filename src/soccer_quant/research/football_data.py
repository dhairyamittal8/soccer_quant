"""Multi-league football-data.co.uk loader for the research study.

`data.providers.football_data_co_uk` is the production adapter: Premier
League only, emitting canonical point-in-time records one row at a time.
That shape is right for a live system and wrong for a ten-league, fourteen-
season walk-forward study over ~45,000 matches, which wants one flat,
columnar table. This module is that table's single source of truth --
every downstream research step reads `load_matches`' output and nothing else.

Odds conventions (football-data.co.uk's own `notes.txt`):

- `PSH/PSD/PSA` -- Pinnacle's *pre-closing* 1X2 price, sampled the Friday
  (midweek: Tuesday) before kickoff. This is the price a bettor could act on.
- `PSCH/PSCD/PSCA` -- Pinnacle's *closing* price: the sharpest public
  estimate of the true probability, and the benchmark every model here is
  judged against. Never used as a model input.
- Pre-closing prices from six named books are kept to compute the best
  price available to a line-shopping bettor. `Max`/`Avg` aggregate columns
  are excluded: they are not a price any one book ever offered.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from soccer_quant.core.exceptions import DomainError
from soccer_quant.pricing.overround import shin_overround_removal

BASE_URL = "https://www.football-data.co.uk/mmz4281"


@dataclass(frozen=True, slots=True)
class League:
    code: str
    name: str
    country: str
    tier: int


LEAGUES: tuple[League, ...] = (
    League("E0", "Premier League", "ENG", 1),
    League("SP1", "La Liga", "ESP", 1),
    League("D1", "Bundesliga", "GER", 1),
    League("I1", "Serie A", "ITA", 1),
    League("F1", "Ligue 1", "FRA", 1),
    League("E1", "Championship", "ENG", 2),
    League("SP2", "La Liga 2", "ESP", 2),
    League("D2", "2. Bundesliga", "GER", 2),
    League("I2", "Serie B", "ITA", 2),
    League("F2", "Ligue 2", "FRA", 2),
)
LEAGUE_BY_CODE = {league.code: league for league in LEAGUES}

PRE_CLOSING_BOOKS: tuple[str, ...] = ("B365", "BW", "IW", "PS", "WH", "VC")
"""Bet365, Bet&Win, Interwetten, Pinnacle, William Hill, VC Bet."""

LIVE_BOOKS: tuple[str, ...] = (*PRE_CLOSING_BOOKS, "BFD", "BV", "PP", "SKB")
"""Books for live line shopping. Betfred, BetVictor, Paddy Power and Sky Bet
appear in football-data.co.uk's files from 2024-25 on; the historical study
keeps `PRE_CLOSING_BOOKS` so its numbers do not shift with coverage changes."""

OUTCOMES: tuple[str, ...] = ("H", "D", "A")


def season_code(start_year: int) -> str:
    """2019 -> "1920", football-data.co.uk's URL segment for 2019-20."""
    return f"{start_year % 100:02d}{(start_year + 1) % 100:02d}"


def season_label(start_year: int) -> str:
    """2019 -> "2019-20"."""
    return f"{start_year}-{(start_year + 1) % 100:02d}"


def download(
    data_dir: Path,
    leagues: Iterable[str],
    start_years: Iterable[int],
    *,
    refresh: bool = False,
    client: httpx.Client | None = None,
) -> list[Path]:
    """Fetch season CSVs into `data_dir`, skipping files already cached."""
    data_dir.mkdir(parents=True, exist_ok=True)
    owned = client is None
    http = client or httpx.Client(timeout=60.0, follow_redirects=True)
    paths: list[Path] = []
    try:
        for start_year in start_years:
            for code in leagues:
                path = data_dir / f"{code}_{season_code(start_year)}.csv"
                if refresh or not path.exists():
                    response = http.get(f"{BASE_URL}/{season_code(start_year)}/{code}.csv")
                    response.raise_for_status()
                    path.write_bytes(response.content)
                paths.append(path)
    finally:
        if owned:
            http.close()
    return paths


def _read_csv(path: Path) -> pd.DataFrame:
    # Older files are latin-1, newer ones UTF-8 with a BOM; a few rows carry
    # trailing empty columns, which `index_col=False` tolerates.
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            return pd.read_csv(path, encoding=encoding, index_col=False, on_bad_lines="skip")
        except UnicodeDecodeError:
            continue
    raise DomainError(f"could not decode {path}")  # pragma: no cover


def _numeric(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame.columns:
        return pd.Series(np.nan, index=frame.index, dtype="float64")
    return pd.to_numeric(frame[column], errors="coerce")


def _parse_dates(raw: pd.Series) -> pd.Series:
    four_digit = pd.to_datetime(raw, format="%d/%m/%Y", errors="coerce")
    two_digit = pd.to_datetime(raw, format="%d/%m/%y", errors="coerce")
    return four_digit.fillna(two_digit)


def normalize_season(raw: pd.DataFrame, league: str, start_year: int) -> pd.DataFrame:
    """One raw season CSV -> the study's flat schema (one row per match)."""
    raw = raw.dropna(subset=["HomeTeam", "AwayTeam", "FTHG", "FTAG"])
    out = pd.DataFrame(
        {
            "league": league,
            "tier": LEAGUE_BY_CODE[league].tier,
            "season": start_year,
            "date": _parse_dates(raw["Date"].astype(str)),
            "home": raw["HomeTeam"].astype(str).str.strip(),
            "away": raw["AwayTeam"].astype(str).str.strip(),
            "hg": _numeric(raw, "FTHG").astype("int64"),
            "ag": _numeric(raw, "FTAG").astype("int64"),
            "hs": _numeric(raw, "HS"),
            "as_": _numeric(raw, "AS"),
            "hst": _numeric(raw, "HST"),
            "ast": _numeric(raw, "AST"),
        },
        index=raw.index,
    )
    out = pd.concat([out, odds_columns(raw)], axis=1)
    out = out.dropna(subset=["date"])
    return out.reset_index(drop=True)


def odds_columns(raw: pd.DataFrame) -> pd.DataFrame:
    """Every odds-derived column the study and the live board use."""
    out = pd.DataFrame(index=raw.index)
    for outcome in OUTCOMES:
        out[f"bfe_open_{outcome}"] = _numeric(raw, f"BFE{outcome}")
        out[f"bfe_close_{outcome}"] = _numeric(raw, f"BFEC{outcome}")
        for prefix, books in (("best_open", PRE_CLOSING_BOOKS), ("live_best_open", LIVE_BOOKS)):
            prices = pd.concat([_numeric(raw, f"{book}{outcome}") for book in books], axis=1)
            prices.columns = list(books)
            has_price = prices.notna().any(axis=1)
            best_book = pd.Series(None, index=raw.index, dtype="object")
            best_book[has_price] = prices[has_price].idxmax(axis=1)
            out[f"{prefix}_{outcome}"] = prices.max(axis=1, skipna=True)
            out[f"{prefix}_book_{outcome}"] = best_book
        out[f"ps_open_{outcome}"] = _numeric(raw, f"PS{outcome}")
        out[f"ps_close_{outcome}"] = _numeric(raw, f"PSC{outcome}")
        out[f"avg_close_{outcome}"] = _numeric(raw, f"AvgC{outcome}")
    out["ps_open_over"] = _numeric(raw, "P>2.5")
    out["ps_open_under"] = _numeric(raw, "P<2.5")
    out["ps_close_over"] = _numeric(raw, "PC>2.5")
    out["ps_close_under"] = _numeric(raw, "PC<2.5")
    return out


def shin_probabilities(prices: np.ndarray) -> np.ndarray:
    """Row-wise Shin de-vig of an (n, k) price matrix via
    `pricing.overround.shin_overround_removal`; NaN rows stay NaN."""
    out = np.full(prices.shape, np.nan)
    for i, row in enumerate(prices):
        if np.all(np.isfinite(row)) and np.all(row > 1.0):
            try:
                book = [Decimal(repr(float(v))) for v in row]
                out[i] = shin_overround_removal(book).probabilities
            except DomainError:
                # A near-zero-margin book: Shin has nothing to attribute the
                # overround to, so fall back to proportional normalisation.
                raw = 1.0 / row
                out[i] = raw / raw.sum()
    return out


def add_fair_probabilities(matches: pd.DataFrame) -> pd.DataFrame:
    """De-vig Pinnacle's opening and closing 1X2 (and O/U 2.5) books."""
    matches = matches.copy()
    for snapshot in ("open", "close"):
        exchange = matches[[f"bfe_{snapshot}_{o}" for o in OUTCOMES]].to_numpy(dtype=float)
        exchange_fair = shin_probabilities(exchange)
        for j, outcome in enumerate(OUTCOMES):
            matches[f"p_bfe_{snapshot}_{outcome}"] = exchange_fair[:, j]
        prices = matches[[f"ps_{snapshot}_{o}" for o in OUTCOMES]].to_numpy(dtype=float)
        fair = shin_probabilities(prices)
        for j, outcome in enumerate(OUTCOMES):
            matches[f"p_{snapshot}_{outcome}"] = fair[:, j]
        ou = matches[[f"ps_{snapshot}_over", f"ps_{snapshot}_under"]].to_numpy(dtype=float)
        matches[f"p_{snapshot}_over"] = shin_probabilities(ou)[:, 0]
    return matches


def load_matches(
    data_dir: Path, leagues: Sequence[str], start_years: Sequence[int]
) -> pd.DataFrame:
    """Every cached season for `leagues` x `start_years`, normalized, de-vigged,
    and sorted by date -- the input to every later stage of the study."""
    frames = []
    for start_year in start_years:
        for code in leagues:
            path = data_dir / f"{code}_{season_code(start_year)}.csv"
            if path.exists():
                frames.append(normalize_season(_read_csv(path), code, start_year))
    if not frames:
        raise DomainError(f"no season files found in {data_dir}")
    matches = pd.concat(frames, ignore_index=True)
    matches["result"] = np.select(
        [matches["hg"] > matches["ag"], matches["hg"] == matches["ag"]], ["H", "D"], "A"
    )
    matches["over"] = (matches["hg"] + matches["ag"] > 2.5).astype("int64")
    matches = add_fair_probabilities(matches)
    matches = matches.sort_values(["date", "league", "home"], kind="stable")
    return matches.reset_index(drop=True)


def overround(prices: Sequence[float]) -> float:
    return math.fsum(1.0 / p for p in prices)

"""Historical matches plus odds from football-data.co.uk season CSVs.

These CSVs are what makes an honest backtest possible on a free budget. The
Odds API's historical endpoint is paid-only, while football-data.co.uk
publishes, per match, several bookmakers' pre-closing 1X2 prices *and*
closing prices, Pinnacle (`PS*` / `PSC*`) included. Download the files you
want, for example `https://www.football-data.co.uk/mmz4281/2324/E0.csv`,
into a local directory (the `/data/` path is gitignored) and point the
backtest at it.

Column conventions (football-data.co.uk notes.txt):

- `Div, Date (dd/mm/yy[yy]), Time (UK), HomeTeam, AwayTeam, FTHG, FTAG`
- Pre-closing 1X2: `<BOOK>H/D/A` for BOOK in B365, BW, IW, PS, WH, VC
- Closing 1X2: `<BOOK>CH/CD/CA` (for example `PSCH`, `B365CH`)
- Over/under 2.5: `B365>2.5`, `P>2.5`, `Max>2.5`, `Avg>2.5` (and `<2.5`), and closing
  `B365C>2.5`, `PC>2.5`, ...

A row with an unparseable date, team, or score is skipped and counted, not
guessed. An odds triple with any missing or invalid (<= 1) price is dropped
for that book only.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

UK = ZoneInfo("Europe/London")

PRE_BOOKS: Mapping[str, str] = {
    "b365": "B365",
    "bw": "BW",
    "iw": "IW",
    "ps": "PS",
    "wh": "WH",
    "vc": "VC",
}
CLOSE_BOOKS: Mapping[str, str] = {k: f"{v}C" for k, v in PRE_BOOKS.items()}
SHARP_BOOK = "ps"
"""Pinnacle: the sharp reference, never a 'bettable' book in the replay."""
SOFT_BOOKS: tuple[str, ...] = tuple(k for k in PRE_BOOKS if k != SHARP_BOOK)

TOTALS_PRE: Mapping[str, str] = {"b365": "B365", "ps": "P", "max": "Max", "avg": "Avg"}
TOTALS_CLOSE: Mapping[str, str] = {"b365": "B365C", "ps": "PC", "max": "MaxC", "avg": "AvgC"}
SOFT_TOTALS_BOOKS: tuple[str, ...] = ("b365", "max")
"""Bettable O/U 2.5 sources. `max` is football-data's best price across the
books it tracks (line shopping). `avg` and Pinnacle (`ps`) are reference only."""

Triple = tuple[Decimal, Decimal, Decimal]
Pair = tuple[Decimal, Decimal]


@dataclass(frozen=True, slots=True)
class HistoricalMatch:
    league: str
    season: int
    """The season's starting year (2023 for 2023-24)."""
    kickoff: datetime
    home: str
    away: str
    home_goals: int
    away_goals: int
    pre_1x2: Mapping[str, Triple] = field(default_factory=dict)
    """Book key to (home, draw, away) pre-closing decimal prices."""
    close_1x2: Mapping[str, Triple] = field(default_factory=dict)
    pre_ou25: Mapping[str, Pair] = field(default_factory=dict)
    """Book key to (over 2.5, under 2.5)."""
    close_ou25: Mapping[str, Pair] = field(default_factory=dict)

    @property
    def outcome_index(self) -> int:
        """0 home win, 1 draw, 2 away win."""
        if self.home_goals > self.away_goals:
            return 0
        return 1 if self.home_goals == self.away_goals else 2

    @property
    def match_id(self) -> str:
        return f"{self.league}:{self.kickoff.date().isoformat()}:{self.home}:{self.away}"


@dataclass(slots=True)
class LoadReport:
    matches: list[HistoricalMatch] = field(default_factory=list)
    skipped_rows: int = 0
    files: int = 0


def _price(row: Mapping[str, str], col: str) -> Decimal | None:
    raw = (row.get(col) or "").strip()
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() and value > 1 else None


def _triple(row: Mapping[str, str], prefix: str) -> Triple | None:
    prices = [_price(row, f"{prefix}{s}") for s in ("H", "D", "A")]
    h, d, a = prices
    if h is None or d is None or a is None:
        return None
    return (h, d, a)


def _pair(row: Mapping[str, str], prefix: str) -> Pair | None:
    over, under = _price(row, f"{prefix}>2.5"), _price(row, f"{prefix}<2.5")
    if over is None or under is None:
        return None
    return (over, under)


def _parse_date(raw: str) -> date:
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"bad date {raw!r}")


def _kickoff(row: Mapping[str, str]) -> datetime:
    day = _parse_date(row["Date"])
    raw_time = (row.get("Time") or "").strip()
    clock = time.fromisoformat(raw_time) if raw_time else time(15, 0)
    return datetime.combine(day, clock, tzinfo=UK).astimezone(UTC)


def parse_rows(rows: Iterable[Mapping[str, str]], report: LoadReport) -> None:
    for row in rows:
        try:
            kickoff = _kickoff(row)
            home, away = row["HomeTeam"].strip(), row["AwayTeam"].strip()
            hg, ag = int(row["FTHG"]), int(row["FTAG"])
            if not home or not away or home == away or hg < 0 or ag < 0:
                raise ValueError("bad teams or score")
        except (KeyError, ValueError, TypeError, AttributeError):
            report.skipped_rows += 1
            continue
        pre = {k: t for k, p in PRE_BOOKS.items() if (t := _triple(row, p)) is not None}
        close = {k: t for k, p in CLOSE_BOOKS.items() if (t := _triple(row, p)) is not None}
        pre_ou = {k: o for k, p in TOTALS_PRE.items() if (o := _pair(row, p)) is not None}
        close_ou = {k: o for k, p in TOTALS_CLOSE.items() if (o := _pair(row, p)) is not None}
        local = kickoff.astimezone(UK)
        season = local.year if local.month >= 7 else local.year - 1
        report.matches.append(
            HistoricalMatch(
                league=(row.get("Div") or "?").strip(),
                season=season,
                kickoff=kickoff,
                home=home,
                away=away,
                home_goals=hg,
                away_goals=ag,
                pre_1x2=pre,
                close_1x2=close,
                pre_ou25=pre_ou,
                close_ou25=close_ou,
            )
        )


def load_csvs(paths: Iterable[Path]) -> LoadReport:
    """Load and chronologically sort matches from football-data.co.uk CSVs.

    Duplicate matches (same league, date, and teams) keep the first copy.
    """
    report = LoadReport()
    for path in sorted(paths):
        # football-data.co.uk files are latin-1 with an occasional BOM.
        with path.open(encoding="latin-1", newline="") as fh:
            parse_rows(csv.DictReader(_strip_bom(fh)), report)
        report.files += 1
    seen: set[str] = set()
    unique = []
    for m in sorted(report.matches, key=lambda m: (m.kickoff, m.league, m.home)):
        if m.match_id not in seen:
            seen.add(m.match_id)
            unique.append(m)
    report.matches = unique
    return report


def _strip_bom(lines: Iterable[str]) -> Iterable[str]:
    for i, line in enumerate(lines):
        yield line.lstrip("﻿ï»¿") if i == 0 else line

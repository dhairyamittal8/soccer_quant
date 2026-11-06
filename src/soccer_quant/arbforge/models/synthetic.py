"""Synthetic football-data.co.uk-format seasons for tests and offline smoke runs.

**Not real data.** No result from it says anything about real markets. It
exists so the full pipeline (load, walk-forward, replay, gate) can be
exercised end to end with no network.

Generative story: each team has latent attack and defence strengths that
drift slowly. Goals are Poisson. A "sharp" book (PS) prices close to the
truth with a small margin. Soft books add a larger margin plus noise, which
occasionally creates the gaps an EV scanner should find. Closing prices
(`*C*`) are closer to the truth than pre-closing prices.
"""

from __future__ import annotations

import csv
import math
import random
from datetime import date, timedelta
from pathlib import Path

from soccer_quant.arbforge.models.history import SYNTHETIC_COLUMN

_BOOKS = ("B365", "BW", "IW", "PS", "WH", "VC")


def _poisson(rng: random.Random, lam: float) -> int:
    threshold, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= threshold:
            return k
        k += 1


def _true_1x2(lh: float, la: float, max_goals: int = 10) -> tuple[float, float, float]:
    def pmf(k: int, lam: float) -> float:
        return math.exp(-lam) * lam**k / math.factorial(k)

    h = d = a = 0.0
    for x in range(max_goals + 1):
        for y in range(max_goals + 1):
            p = pmf(x, lh) * pmf(y, la)
            if x > y:
                h += p
            elif x == y:
                d += p
            else:
                a += p
    total = h + d + a
    return h / total, d / total, a / total


def _price(rng: random.Random, p: float, margin: float, noise: float) -> str:
    noisy = min(max(p * math.exp(rng.gauss(0.0, noise)), 0.01), 0.97)
    return f"{max(1.01, 1.0 / (noisy * (1 + margin))):.2f}"


def write_league(
    path: Path,
    *,
    div: str = "E0",
    first_season: int = 2019,
    seasons: int = 4,
    teams: int = 12,
    seed: int = 0,
    mark: bool = True,
) -> Path:
    """Write `seasons` double round-robin seasons for one league to `path`.

    Rows carry `SYNTHETIC_COLUMN=1` (unless `mark=False`, for tests that
    stand in for real data), so the backtest can't record a gate from them
    even when they're passed with `--csv`."""
    rng = random.Random(seed)
    names = [f"{div}-Team{i:02d}" for i in range(teams)]
    attack = {t: rng.gauss(0.0, 0.25) for t in names}
    defence = {t: rng.gauss(0.0, 0.25) for t in names}
    fields = ["Div", "Date", "Time", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR"]
    if mark:
        fields.append(SYNTHETIC_COLUMN)
    for b in _BOOKS:
        fields += [f"{b}H", f"{b}D", f"{b}A", f"{b}CH", f"{b}CD", f"{b}CA"]
    for pre in ("P", "B365", "Max", "Avg"):
        close = "PC" if pre == "P" else f"{pre}C"
        fields += [f"{pre}>2.5", f"{pre}<2.5", f"{close}>2.5", f"{close}<2.5"]
    rows: list[dict[str, str]] = []
    for s in range(seasons):
        year = first_season + s
        fixtures = [(h, a) for h in names for a in names if h != a]
        rng.shuffle(fixtures)
        day = date(year, 8, 10)
        per_round = teams // 2
        for i, (home, away) in enumerate(fixtures):
            if i and i % per_round == 0:
                day += timedelta(days=7)
                for t in names:  # slow drift in true strength
                    attack[t] += rng.gauss(0.0, 0.02)
                    defence[t] += rng.gauss(0.0, 0.02)
            lh = math.exp(0.25 + attack[home] - defence[away])
            la = math.exp(0.0 + attack[away] - defence[home])
            hg, ag = _poisson(rng, lh), _poisson(rng, la)
            truth = _true_1x2(lh, la)
            p_over = 1.0 - sum(
                math.exp(-(lh + la)) * (lh + la) ** k / math.factorial(k) for k in range(3)
            )
            row = {
                "Div": div,
                "Date": day.strftime("%d/%m/%Y"),
                "Time": "15:00",
                "HomeTeam": home,
                "AwayTeam": away,
                "FTHG": str(hg),
                "FTAG": str(ag),
                "FTR": "H" if hg > ag else "D" if hg == ag else "A",
            }
            if mark:
                row[SYNTHETIC_COLUMN] = "1"
            for b in _BOOKS:
                sharp = b == "PS"
                margin, noise = (0.025, 0.02) if sharp else (0.055, 0.035)
                for side, p in zip("HDA", truth, strict=True):
                    row[f"{b}{side}"] = _price(rng, p, margin, noise)
                    row[f"{b}C{side}"] = _price(rng, p, margin, noise * 0.5)
            for pre, margin, noise in (
                ("P", 0.025, 0.03),
                ("B365", 0.06, 0.04),
                ("Max", 0.02, 0.04),
                ("Avg", 0.05, 0.02),
            ):
                close = "PC" if pre == "P" else f"{pre}C"
                row[f"{pre}>2.5"] = _price(rng, p_over, margin, noise)
                row[f"{pre}<2.5"] = _price(rng, 1 - p_over, margin, noise)
                row[f"{close}>2.5"] = _price(rng, p_over, margin, noise * 0.5)
                row[f"{close}<2.5"] = _price(rng, 1 - p_over, margin, noise * 0.5)
            rows.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="latin-1") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return path

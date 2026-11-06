"""Season labels come from each league's calendar (review round 2, bug #2)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from soccer_quant.arbforge.models.history import LoadReport, parse_rows


def weekly(div: str, start: date, end: date) -> list[dict[str, str]]:
    out = []
    day = start
    while day <= end:
        out.append(
            {
                "Div": div,
                "Date": day.strftime("%d/%m/%Y"),
                "Time": "15:00",
                "HomeTeam": "A",
                "AwayTeam": "B",
                "FTHG": "1",
                "FTAG": "0",
            }
        )
        day += timedelta(days=7)
    return out


def season_of(rows: list[dict[str, str]]) -> dict[date, int]:
    report = LoadReport()
    parse_rows(rows, report)
    return {m.kickoff.date(): m.season for m in report.matches}


def test_covid_restart_stays_in_2019_20() -> None:
    rows = [
        *weekly("E0", date(2019, 8, 9), date(2020, 3, 9)),
        # 100-day lockdown, restart 17 Jun, last 2019-20 match 26 Jul
        *weekly("E0", date(2020, 6, 17), date(2020, 7, 26)),
        *weekly("E0", date(2020, 9, 12), date(2021, 5, 23)),
    ]
    s = season_of(rows)
    assert {v for d, v in s.items() if d < date(2020, 9, 1)} == {2019}
    assert s[date(2020, 7, 22)] == 2019  # was 2020 with the per-row month rule
    assert s[date(2020, 9, 12)] == 2020
    assert s[date(2021, 5, 22)] == 2020


def test_serie_a_august_finish_and_world_cup_break() -> None:
    rows = [
        *weekly("I1", date(2019, 8, 24), date(2020, 8, 2)),
        *weekly("I1", date(2020, 9, 19), date(2021, 5, 23)),
        *weekly("I1", date(2022, 8, 13), date(2022, 11, 13)),
        *weekly("I1", date(2023, 1, 4), date(2023, 6, 4)),
    ]
    s = season_of(rows)
    assert s[date(2020, 8, 1)] == 2019
    assert s[date(2020, 9, 19)] == 2020
    assert s[date(2022, 8, 13)] == 2022  # a missing 2021-22 file doesn't shift labels
    assert s[date(2023, 1, 4)] == 2022  # World Cup break isn't a season break


def test_leagues_are_labelled_independently() -> None:
    rows = [
        *weekly("E0", date(2020, 6, 17), date(2020, 7, 26)),
        *weekly("SP1", date(2020, 6, 11), date(2020, 7, 19)),
    ]
    assert set(season_of(rows).values()) == {2019}


def test_normal_season_rollover() -> None:
    rows = [
        *weekly("E0", date(2023, 8, 11), date(2024, 5, 19)),
        *weekly("E0", date(2024, 8, 16), date(2024, 9, 1)),
    ]
    s = season_of(rows)
    assert s[date(2024, 5, 17)] == 2023
    assert s[date(2024, 8, 16)] == 2024


def test_utf8_and_latin1_files_decode_to_the_same_name(tmp_path: Path) -> None:
    from soccer_quant.arbforge.models.history import load_csvs

    header = "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG\n"
    (tmp_path / "a.csv").write_bytes(
        (header + "SP1,10/08/2023,20:00,Alavés,Getafe,1,0\n").encode("latin-1")
    )
    (tmp_path / "b.csv").write_bytes(
        (header + "SP1,10/08/2024,20:00,Alavés,Getafe,1,0\n").encode("utf-8")
    )
    report = load_csvs(sorted(tmp_path.glob("*.csv")))
    assert {m.home for m in report.matches} == {"Alavés"}
    assert report.synthetic_rows == 0

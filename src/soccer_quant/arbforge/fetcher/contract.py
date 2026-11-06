"""The Odds API v4 response contract, as ArbForge relies on it.

`normalize` is deliberately tolerant: it skips malformed pieces and counts
them. This module is the strict view, used to *detect drift*. If a real
response stops matching what the fixtures and normalizer assume, `check_*`
reports exactly where, rather than letting the normalizer quietly reject
everything. Extra fields are allowed, because the API adds them over time.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow")


class Outcome(_Model):
    name: str = Field(min_length=1)
    price: float = Field(gt=1.0)
    point: float | None = None


class Market(_Model):
    key: str = Field(min_length=1)
    last_update: str | None = None
    outcomes: list[Outcome]


class Bookmaker(_Model):
    key: str = Field(min_length=1)
    title: str | None = None
    last_update: str
    markets: list[Market]


class OddsEvent(_Model):
    id: str = Field(min_length=1)
    sport_key: str
    commence_time: str
    home_team: str
    away_team: str
    bookmakers: list[Bookmaker] = []


class ScoreEntry(_Model):
    name: str
    score: str


class ScoreEvent(_Model):
    id: str
    sport_key: str
    commence_time: str
    completed: bool
    home_team: str
    away_team: str
    scores: list[ScoreEntry] | None = None


_ODDS = TypeAdapter(list[OddsEvent])
_SCORES = TypeAdapter(list[ScoreEvent])


def _problems(adapter: TypeAdapter[Any], payload: Any) -> list[str]:
    try:
        adapter.validate_python(payload)
    except ValidationError as exc:
        return [f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()]
    return []


def check_odds(payload: Any) -> list[str]:
    """Empty list = the payload matches the contract."""
    return _problems(_ODDS, payload)


def check_scores(payload: Any) -> list[str]:
    return _problems(_SCORES, payload)

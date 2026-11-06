"""Turn The Odds API JSON into typed rows, rejecting malformed data at the edge.

Malformed pieces (non-numeric price, price <= 1, missing fields) are skipped
and counted in `NormalizedOdds.rejected`. They are never coerced. A single bad
bookmaker entry must not poison the rest of the response, and silently
"fixing" a price is exactly the kind of thing that manufactures a fake arb.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from soccer_quant.arbforge.db import from_iso

DRAW = "Draw"


@dataclass(frozen=True, slots=True)
class EventRow:
    event_id: str
    sport_key: str
    commence_time: datetime
    home_team: str
    away_team: str


@dataclass(frozen=True, slots=True)
class QuoteRow:
    event_id: str
    bookmaker: str
    market: str
    outcome: str
    point: str
    """'' for markets without a line. Otherwise the line as the API sent it,
    normalized via Decimal (for example '2.5')."""
    price: Decimal
    book_last_update: datetime


@dataclass(slots=True)
class NormalizedOdds:
    events: list[EventRow] = field(default_factory=list)
    quotes: list[QuoteRow] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ScoreRow:
    event: EventRow
    home_score: int
    away_score: int


def _decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def _point(raw: Any) -> str | None:
    if raw is None:
        return ""
    value = _decimal(raw)
    return None if value is None else format(value.normalize(), "f")


def _event(raw: dict[str, Any]) -> EventRow:
    return EventRow(
        event_id=str(raw["id"]),
        sport_key=str(raw["sport_key"]),
        commence_time=from_iso(str(raw["commence_time"])),
        home_team=str(raw["home_team"]),
        away_team=str(raw["away_team"]),
    )


def normalize_odds(payload: Iterable[dict[str, Any]]) -> NormalizedOdds:
    out = NormalizedOdds()
    for raw_event in payload:
        try:
            event = _event(raw_event)
        except (KeyError, ValueError, TypeError) as exc:
            out.rejected.append(f"event {raw_event.get('id')!r}: {exc!r}")
            continue
        out.events.append(event)
        for book in raw_event.get("bookmakers") or []:
            book_key = book.get("key")
            for market in book.get("markets") or []:
                market_key = market.get("key")
                stamp = market.get("last_update") or book.get("last_update")
                try:
                    updated = from_iso(str(stamp))
                except (ValueError, TypeError):
                    out.rejected.append(
                        f"{event.event_id}/{book_key}/{market_key}: bad last_update"
                    )
                    continue
                for outcome in market.get("outcomes") or []:
                    price = _decimal(outcome.get("price"))
                    point = _point(outcome.get("point"))
                    name = outcome.get("name")
                    if not (book_key and market_key and name) or point is None:
                        out.rejected.append(f"{event.event_id}/{book_key}/{market_key}: incomplete")
                        continue
                    if price is None or price <= 1:
                        out.rejected.append(
                            f"{event.event_id}/{book_key}/{market_key}/{name}: bad price "
                            f"{outcome.get('price')!r}"
                        )
                        continue
                    out.quotes.append(
                        QuoteRow(
                            event_id=event.event_id,
                            bookmaker=str(book_key),
                            market=str(market_key),
                            outcome=str(name),
                            point=point,
                            price=price,
                            book_last_update=updated,
                        )
                    )
    return out


def normalize_scores(payload: Iterable[dict[str, Any]]) -> list[ScoreRow]:
    """Completed games with both scores present. Everything else is ignored."""
    rows: list[ScoreRow] = []
    for raw in payload:
        if not raw.get("completed"):
            continue
        try:
            event = _event(raw)
            by_name = {s["name"]: int(s["score"]) for s in raw.get("scores") or []}
            rows.append(
                ScoreRow(
                    event=event,
                    home_score=by_name[event.home_team],
                    away_score=by_name[event.away_team],
                )
            )
        except (KeyError, ValueError, TypeError):
            continue
    return rows


def normalize_events(payload: Iterable[dict[str, Any]]) -> list[EventRow]:
    """Event rows from the `/events` endpoint. Malformed entries are skipped."""
    out: list[EventRow] = []
    for raw in payload:
        try:
            out.append(_event(raw))
        except (KeyError, ValueError, TypeError):
            continue
    return out

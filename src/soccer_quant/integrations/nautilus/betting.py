"""Backtest-only NautilusTrader replay of the ArbForge paper ledger (ADR-0016).

**No live trading.** This module uses `nautilus_trader.backtest` and model
types only. `nautilus_trader.adapters` (Betfair and other venues) and
`nautilus_trader.live` are banned by `scripts/check_third_party_boundaries.py`.

What it does: every staked paper bet becomes a Nautilus `BettingInstrument`
on a synthetic `ARBFORGE` venue with a `BETTING` account. A quote at the
bet's logged price is played at its flag time, and a strategy submits a
**back** order (Nautilus's convention, as in its Betfair mapping: BACK =
`OrderSide.SELL`) for the logged stake. The engine runs, and fills are read
back from Nautilus's cache.

It's an independent check of the ledger, because Nautilus has to fill every
paper bet at exactly the logged price and stake, in chronological order.
P&L is then recomputed **from Nautilus's fills** (filled quantity and
average price), not from ledger rows, and compared with
`arbforge.paper.summarize`.

Limit: Nautilus doesn't settle sports-event outcomes in a backtest (a
Betfair market settles venue-side). Settlement therefore applies the result
recorded in the ledger to each Nautilus fill using back-bet arithmetic:
won `q*(px-1)`, lost `-q`, push or void `0`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from typing import Any

import pandas as pd
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.config import LoggingConfig, StrategyConfig
from nautilus_trader.core.datetime import dt_to_unix_nanos
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.data import QuoteTick
from nautilus_trader.model.enums import AccountType, BookType, OmsType, OrderSide, OrderStatus
from nautilus_trader.model.identifiers import ClientOrderId, InstrumentId, TraderId, Venue
from nautilus_trader.model.instruments import BettingInstrument
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy

VENUE = Venue("ARBFORGE")
"""Synthetic venue. These instruments are research projections, not a claim
that any exchange listed them."""

_ZERO = Decimal("0")
_LIQUIDITY = Quantity(1_000_000, 2)


@dataclass(frozen=True, slots=True)
class LedgerBet:
    """One staked paper bet, engine-agnostic (read from the ArbForge DB)."""

    bet_id: int
    event_id: str
    event_name: str
    kickoff: datetime
    market: str
    point: str
    outcome: str
    flagged_at: datetime
    price: Decimal
    stake: Decimal
    result: str | None
    """'win' | 'loss' | 'push' | 'void', or None while unsettled."""


@dataclass(frozen=True, slots=True)
class NautilusFill:
    bet_id: int
    instrument_id: str
    side: str
    price: Decimal
    quantity: Decimal


@dataclass(slots=True)
class ReplayReport:
    fills: list[NautilusFill] = field(default_factory=list)
    unfilled: list[int] = field(default_factory=list)
    """Bet ids Nautilus did not fill exactly (status, price or quantity)."""
    settled: int = 0
    pnl: Decimal = _ZERO
    """Settled P&L computed from Nautilus fills plus ledger results."""

    @property
    def consistent(self) -> bool:
        return not self.unfilled


def load_ledger_bets(conn: sqlite3.Connection) -> list[LedgerBet]:
    """Every staked paper bet, oldest flag first."""
    rows = conn.execute(
        """SELECT b.bet_id, b.event_id, e.home_team, e.away_team, e.commence_time, b.market,
                  b.point, b.outcome, b.flagged_at, b.price, b.stake, s.result
           FROM paper_bets b JOIN events e ON e.event_id = b.event_id
           LEFT JOIN effective_settlements s ON s.bet_id = b.bet_id
           WHERE CAST(b.stake AS REAL) > 0
           ORDER BY b.flagged_at, b.bet_id"""
    ).fetchall()
    return [
        LedgerBet(
            bet_id=r["bet_id"],
            event_id=r["event_id"],
            event_name=f"{r['home_team']} v {r['away_team']}",
            kickoff=datetime.fromisoformat(r["commence_time"]),
            market=r["market"],
            point=r["point"],
            outcome=r["outcome"],
            flagged_at=datetime.fromisoformat(r["flagged_at"]),
            price=Decimal(r["price"]),
            stake=Decimal(r["stake"]),
            result=r["result"],
        )
        for r in rows
    ]


def _int_id(*parts: str) -> int:
    # 7 hex digits: fits the signed 32-bit ids Nautilus uses for betting ids.
    return int(sha256("|".join(parts).encode()).hexdigest()[:7], 16)


def _precision(values: Sequence[Decimal]) -> int:
    return max([2, *(max(0, -int(v.normalize().as_tuple().exponent)) for v in values)])


def betting_instrument(bet: LedgerBet, *, price_precision: int) -> BettingInstrument:
    """Deterministic Nautilus instrument for one (event, market, point, selection)."""
    market_key = f"{bet.market}{(' ' + bet.point) if bet.point else ''}"
    ts = dt_to_unix_nanos(pd.Timestamp(bet.flagged_at))
    return BettingInstrument(
        venue_name=VENUE.value,
        event_type_id=1,
        event_type_name="Soccer",
        competition_id=1,
        competition_name="ArbForge",
        event_id=_int_id(bet.event_id),
        event_name=bet.event_name,
        event_country_code="XX",
        event_open_date=pd.Timestamp(bet.kickoff),
        betting_type="ODDS",
        market_id=f"AF.{_int_id(bet.event_id, market_key)}",
        market_name=market_key,
        market_start_time=pd.Timestamp(bet.kickoff),
        market_type=bet.market.upper(),
        selection_id=_int_id(bet.event_id, market_key, bet.outcome),
        selection_name=bet.outcome,
        currency="USD",
        selection_handicap=float(bet.point) if bet.point else 0.0,
        price_precision=price_precision,
        size_precision=2,
        ts_event=ts,
        ts_init=ts,
    )


class _ReplayConfig(StrategyConfig, frozen=True):
    pass


class _PaperReplay(Strategy):  # type: ignore[misc]
    """Submits one back (SELL) market order per paper bet at its quote tick."""

    def __init__(self, orders: dict[int, tuple[InstrumentId, int, Quantity]]) -> None:
        super().__init__(_ReplayConfig())
        self._orders = orders
        self.client_ids: dict[int, ClientOrderId] = {}

    def on_start(self) -> None:
        for instrument_id in {o[0] for o in self._orders.values()}:
            self.subscribe_quote_ticks(instrument_id)

    def on_quote_tick(self, tick: Any) -> None:
        for bet_id, (instrument_id, ts, qty) in self._orders.items():
            if instrument_id == tick.instrument_id and ts == tick.ts_event:
                order = self.order_factory.market(instrument_id, OrderSide.SELL, qty)
                self.client_ids[bet_id] = order.client_order_id
                self.submit_order(order)


def _settle(fill: NautilusFill, result: str | None) -> Decimal | None:
    if result is None:
        return None
    if result == "win":
        return fill.quantity * (fill.price - 1)
    if result == "loss":
        return -fill.quantity
    return _ZERO


def replay(bets: Sequence[LedgerBet], *, starting_balance: Decimal) -> ReplayReport:
    """Run the paper bets through a Nautilus `BacktestEngine`."""
    report = ReplayReport()
    if not bets:
        return report
    precision = _precision([b.price for b in bets])
    engine = BacktestEngine(
        BacktestEngineConfig(
            trader_id=TraderId("ARBFORGE-001"), logging=LoggingConfig(bypass_logging=True)
        )
    )
    try:
        engine.add_venue(
            VENUE,
            oms_type=OmsType.NETTING,
            account_type=AccountType.BETTING,
            base_currency=USD,
            starting_balances=[Money(starting_balance, USD)],
            book_type=BookType.L1_MBP,
        )
        instruments: dict[str, BettingInstrument] = {}
        selections: dict[str, tuple[str, str, str, str]] = {}
        orders: dict[int, tuple[InstrumentId, int, Quantity]] = {}
        ticks: list[QuoteTick] = []
        for i, bet in enumerate(bets):
            instrument = betting_instrument(bet, price_precision=precision)
            key = instrument.id.value
            selection = (bet.event_id, bet.market, bet.point, bet.outcome)
            if selections.setdefault(key, selection) != selection:
                # 28-bit hashed ids: refuse to merge two selections silently.
                raise ValueError(
                    f"Nautilus id collision: {selections[key]} and {selection} -> {key}"
                )
            if key not in instruments:
                instruments[key] = instrument
                engine.add_instrument(instrument)
            # +i ns keeps every bet's quote a distinct, ordered event.
            ts = dt_to_unix_nanos(pd.Timestamp(bet.flagged_at)) + i
            px = Price(bet.price, precision)
            ticks.append(QuoteTick(instrument.id, px, px, _LIQUIDITY, _LIQUIDITY, ts, ts))
            orders[bet.bet_id] = (instrument.id, ts, Quantity(bet.stake, 2))
        engine.add_data(ticks)
        strategy = _PaperReplay(orders)
        engine.add_strategy(strategy)
        engine.run()

        for bet in bets:
            client_id = strategy.client_ids.get(bet.bet_id)
            order = engine.cache.order(client_id) if client_id else None
            if (
                order is None
                or order.status != OrderStatus.FILLED
                or Decimal(str(order.avg_px)) != bet.price
                or order.filled_qty.as_decimal() != bet.stake
            ):
                report.unfilled.append(bet.bet_id)
                continue
            fill = NautilusFill(
                bet_id=bet.bet_id,
                instrument_id=order.instrument_id.value,
                side="BACK",
                price=Decimal(str(order.avg_px)),
                quantity=order.filled_qty.as_decimal(),
            )
            report.fills.append(fill)
            pnl = _settle(fill, bet.result)
            if pnl is not None:
                report.settled += 1
                report.pnl += pnl
    finally:
        engine.dispose()
    return report

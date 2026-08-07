"""The live trading dashboard: an in-process `Textual` terminal subscribed
directly to the `EventBus` (Milestone 14 commit 4, ADR-0013).

`state.py` is the framework-agnostic aggregate every panel reads --
testable with no terminal involved. `app.py` is the `Textual` application
itself: the widgets, the dark-theme styling, and the thread bridge that
lets a bus delivering from a feed thread repaint safely on Textual's own.

Run it against a replay feed with `python -m soccer_quant.terminal`.
"""

from __future__ import annotations

from soccer_quant.terminal.app import DashboardApp
from soccer_quant.terminal.state import (
    ActivityEntry,
    FixtureBook,
    MarketTick,
    PortfolioSnapshot,
    RiskSnapshot,
    SystemHealthSnapshot,
    TerminalState,
)

__all__ = [
    "ActivityEntry",
    "DashboardApp",
    "FixtureBook",
    "MarketTick",
    "PortfolioSnapshot",
    "RiskSnapshot",
    "SystemHealthSnapshot",
    "TerminalState",
]

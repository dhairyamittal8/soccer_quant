"""Read-only local web dashboard: live opportunities and paper P&L."""

from __future__ import annotations

from soccer_quant.arbforge.dashboard.app import LOOPBACK_HOSTS, make_handler, make_server
from soccer_quant.arbforge.dashboard.state import build_state

__all__ = ["LOOPBACK_HOSTS", "build_state", "make_handler", "make_server"]

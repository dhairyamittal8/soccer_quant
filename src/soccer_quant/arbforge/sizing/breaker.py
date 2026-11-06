"""Drawdown circuit breaker, shared by the live scanner and the backtest.

While the bankroll is more than `drawdown_halt_fraction` below its peak,
+EV flags are logged (so their CLV is still measured) but staked at 0.
A halt that never lifted would freeze a paper bankroll forever (no stakes,
no P&L, no recovery), so it is a **cooldown**: after `drawdown_halt_days`
the peak resets to the bankroll at that moment and staking resumes, at the
new, smaller bankroll. A second leg down trips it again.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from soccer_quant.arbforge.config import ArbForgeSettings


@dataclass(slots=True)
class CircuitBreaker:
    fraction: Decimal
    cooldown: timedelta
    peak: Decimal
    bankroll: Decimal
    halted_at: datetime | None = None

    @classmethod
    def from_settings(cls, settings: ArbForgeSettings, start: Decimal) -> CircuitBreaker:
        return cls(
            fraction=Decimal(str(settings.drawdown_halt_fraction)),
            cooldown=timedelta(days=settings.drawdown_halt_days),
            peak=start,
            bankroll=start,
        )

    def _expire(self, at: datetime) -> None:
        if self.halted_at is not None and at - self.halted_at >= self.cooldown:
            self.halted_at = None
            self.peak = self.bankroll

    def update(self, at: datetime, bankroll: Decimal) -> None:
        """Record the bankroll after a settlement at time `at` (in order)."""
        self._expire(at)
        self.bankroll = bankroll
        self.peak = max(self.peak, bankroll)
        if self.halted_at is None and bankroll < self.peak * (1 - self.fraction):
            self.halted_at = at

    def reason(self, now: datetime) -> str | None:
        """Why staking is halted at `now`, or None."""
        self._expire(now)
        if self.halted_at is None:
            return None
        until = self.halted_at + self.cooldown
        return (
            f"drawdown halt: bankroll {self.bankroll:.2f} fell below "
            f"{1 - self.fraction:.0%} of peak {self.peak:.2f}; staking resumes "
            f"{until:%Y-%m-%d}"
        )

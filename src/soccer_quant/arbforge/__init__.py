"""ArbForge: paper-trading arbitrage and +EV research on soccer odds.

Paper trading only (see CLAUDE.md). Nothing in this package places a bet,
logs in to a sportsbook, or automates a sportsbook account. It reads odds
from The Odds API, finds arbitrage and +EV opportunities, sizes them with
0.25 fractional Kelly capped at 5% of bankroll, and logs every flagged bet,
along with its closing line and result, to a local SQLite paper ledger.

Subpackages:

- `fetcher`: The Odds API v4 client and normalization into SQLite.
- `scanner`: arbitrage and +EV-versus-no-vig-consensus detection.
- `sizing`: stake sizing on top of `risk.staking.FractionalKelly`.
- `paper`: the append-only paper ledger.
- `models`: an Elo baseline and a walk-forward runner over the existing models.
- `backtest`: historical replay, and the gate a model must pass (beating
  naive baselines) before it is trusted.
- `dashboard`: a read-only local web page.
"""

from __future__ import annotations

__all__: list[str] = []

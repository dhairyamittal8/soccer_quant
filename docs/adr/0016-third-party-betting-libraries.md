# ADR-0016: Third-party betting libraries (WagerBrain, sports-betting, NautilusTrader) and ArbForge's deviations

- Status: Accepted
- Date: 2026-11-06
- Related: ADR-0002 (Nautilus boundary), ADR-0004 (fractional Kelly), ADR-0005 (storage split), ADR-0013 (terminal dashboard), `CLAUDE.md` hard rules

## Context

ArbForge (`src/soccer_quant/arbforge/`) is a paper-trading subsystem that must
never place real bets (CLAUDE.md rule 1). Three external repositories were
requested for integration. Each was audited by reading its code, license,
and activity:

| Library | Finding |
|---|---|
| `sedemmler/WagerBrain` (MIT, last commit 2020-05) | Small odds-math package. `basic_kelly_criterion` computes `(b·q − p)/b`, which is **sign-flipped** relative to Kelly's `(b·p − q)/b`: it recommends staking on −EV bets and nothing on +EV ones. Arbitrage is 2-way only (no soccer Draw), with implied probabilities rounded to 3 dp. `decimal_odds(int)` passes −99..99 through unconverted. It bundles 7 MB of US-sports data and a scraper for kenpom.com and basketball-reference.com. |
| `georgedouzas/sports-betting` (MIT, active; PyPI `sports-betting`) | Useful dataloaders (football-data.co.uk, The Odds API), sklearn-style bettors, and a time-series backtest. **Also ships `sportsbet.execution`**, which drives a real browser via Playwright to place bets on the user's own sportsbook account with credentials from environment variables, plus `sportsbet.mcp` (exposes that as an agent tool) and `sportsbet.cli`. Its Odds API source reads `ODDS_API_KEY` from the environment, and it (de)serializes models with `cloudpickle`. |
| `nautechsystems/nautilus_trader` (LGPL-3.0) | Already a dependency (ADR-0002). Provides `BettingInstrument`, a `BETTING` account type, and `BacktestEngine`. **Also ships live venue adapters** (`nautilus_trader.adapters.betfair`, …) and live nodes (`nautilus_trader.live`) that place real orders. |

## Decision

1. **WagerBrain is not a dependency.** Its correct formulas (odds-format
   conversion, implied probability, overround, exchange-commission-adjusted
   margin) are ported, without rounding and with MIT attribution, into
   `arbforge/oddsmath.py`. Its Kelly function is **not** ported. A test pins
   the sign error so it can't be reintroduced. ArbForge sizing stays on
   `risk.staking.FractionalKelly` (ADR-0004).
2. **sports-betting is an optional extra** (`uv sync --extra sportsbet`),
   importable only from `integrations/sportsbet/`. `sportsbet.execution`,
   `sportsbet.mcp`, and `sportsbet.cli` are banned everywhere, and its
   `[execution]` extra (Playwright) is never installed. Its bettors are
   wrapped as walk-forward `Predictor`s, so they must pass ArbForge's own
   trust gate (CLAUDE.md rule 3) like any in-house model. ArbForge never
   calls its `load_*` helpers on files it did not create in the same process,
   because `cloudpickle` load executes code. API keys are passed from
   `Settings`, never through its environment lookup.
3. **NautilusTrader stays behind ADR-0002's boundary and is now
   backtest-only.** `nautilus_trader.adapters` and `nautilus_trader.live` are
   banned everywhere. `integrations/nautilus/betting.py` replays ArbForge
   paper bets through `BacktestEngine` with a simulated `BETTING` venue, as an
   independent check of ledger P&L. This narrows ADR-0002's long-term "live
   execution via Betfair" path: it requires a new ADR that explicitly
   supersedes CLAUDE.md rule 1, and that is not something ArbForge will ever do.
4. **Enforcement.** `scripts/check_third_party_boundaries.py` (replacing
   `check_nautilus_import_boundary.py`) runs in `make lint` and CI. It checks
   static imports and literal `importlib.import_module`/`__import__` calls in
   `src/`, and the banned submodules in `tests/` and `scripts/` too.
5. **ArbForge deviations recorded here:**
   - It uses **SQLite** (`arbforge/db.py`) despite ADR-0005's "no SQLite".
     It is a single-user, local paper ledger whose append-only guarantees are
     enforced by triggers, and it does not replace the DuckDB/Parquet zones
     or the Postgres metadata store.
   - It has a **local browser dashboard** despite ADR-0013's terminal-only
     choice. It is read-only, bound to loopback, and GET-only.

## Consequences

- Installing `sports-betting` still puts `sportsbet.execution`'s *code* on
  disk. Safety comes from never importing it (enforced by lint) and never
  installing Playwright, not from its absence. This cost is accepted for an
  actively maintained, MIT-licensed dataloader and evaluation stack.
- Tests for the extra use `pytest.importorskip` and run in CI because CI
  syncs `--extra sportsbet`.
- Any future change that wants real execution must first replace CLAUDE.md
  rule 1 by an explicit human decision. Lint will fail until then.

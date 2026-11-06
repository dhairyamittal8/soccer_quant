# ArbForge runbook (paper trading only)

ArbForge finds soccer arbitrage and +EV prices, sizes them for a notional
$100 bankroll, and logs every flag to an append-only paper ledger. It never
places bets. The hard rules are in [`CLAUDE.md`](../CLAUDE.md).

## One-time setup

```bash
make install                  # includes the optional sports-betting extra
cp .env.example .env          # then set SOCCER_QUANT_ARBFORGE__ODDS_API_KEY
```

## Prove the edge first (backtest + gate)

1. Download football-data.co.uk season CSVs, at least 3 seasons per league.
   For example `https://www.football-data.co.uk/mmz4281/2324/E0.csv`
   (E0 = EPL, SP1, D1, I1, F1), saved under `data/football_data/`.
2. Run the walk-forward backtest and record the gate results:

```bash
uv run python -m soccer_quant.arbforge.backtest --csv data/football_data/ --record
```

To be trusted, a strategy must beat the constant baseline's log loss (pooled
and on most folds), make at least 100 bets, have mean CLV > 0 against the
Pinnacle no-vig close, and beat the naive `favourite_flat` ROI. `--synthetic`
runs the same pipeline on generated data, for smoke testing only. Synthetic
results can never be recorded or trusted.

## Daily paper loop

| Step | Command | Credits |
|---|---|---|
| Estimate cost | `uv run python -m soccer_quant.arbforge.fetcher cost` | 0 |
| Refresh kickoff times | `... arbforge.fetcher events` | 0 (free endpoint) |
| See the budgeted schedule | `... arbforge.fetcher plan` | 0 |
| Automate fetching (cron every 5 min) | `... arbforge.fetcher due` | only planned sweeps |
| Pull odds (a few times a day, plus once ~5 min before kickoffs) | `... arbforge.fetcher odds` | ~12 per sweep |
| Scan and log flags | `uv run python -m soccer_quant.arbforge scan` | 0 |
| Record closing lines (after kickoff) | `... arbforge close` | 0 |
| Pull final scores | `... arbforge.fetcher scores` | ~2 per league |
| Settle | `... arbforge settle` | 0 |
| Summary (incl. attribution) | `... arbforge summary` | 0 |
| Daily report + CLV drift alert | `... arbforge report` → `data/reports/YYYY-MM-DD.md` | 0 |
| Cross-check the ledger in NautilusTrader | `uv run python -m soccer_quant.arbforge verify` | 0 |
| Dashboard (decimal/American toggle) | `uv run python -m soccer_quant.arbforge.dashboard` → http://127.0.0.1:8765 | 0 |

The free Odds API tier is about 500 credits a month, so schedule sweeps
sparingly. The fetcher hard-stops below `min_credits_reserve` (50).

## Third-party integrations (ADR-0016)

| Library | How it's used | What is banned |
|---|---|---|
| sports-betting (optional extra) | `--models sportsbet_odds_comparison,sportsbet_classifier` in the backtest. Its bettors run through ArbForge's walk-forward and trust gate on ArbForge's as-of features. | `sportsbet.execution` / `.mcp` / `.cli` (real sportsbook automation). Its `[execution]` extra. Loading pickles. |
| NautilusTrader | `arbforge verify`: every staked paper bet is replayed as a BACK order through `BacktestEngine` on a synthetic BETTING venue, and fills and P&L must match the ledger. | `nautilus_trader.adapters` (Betfair etc.), `nautilus_trader.live`. |
| WagerBrain | Not installed. Its correct odds math is ported to `arbforge/oddsmath.py` (American/fractional odds, commission margin). | Importing it. Its Kelly is sign-flipped. |

`make lint` enforces all of this via `scripts/check_third_party_boundaries.py`.

## Known limits

- US books plus Pinnacle as the reference. A sharp consensus from US books
  alone is weak, so when Pinnacle doesn't quote a market, the fallback is a
  leave-one-out median and is labelled as such.
- The Odds API fixtures in `tests/fixtures/arbforge/odds_api/` were
  hand-built in the v4 shape (the sandbox couldn't reach the API). Verify
  them against a real response once a key is set.
- Nautilus doesn't settle sports outcomes in a backtest. `verify` applies the
  ledger's recorded results to Nautilus's fills.
- On a $100 bankroll with a $1 minimum bet, many small edges and arbs size
  to $0 or die after rounding. They are still logged (stake 0) so their CLV
  is measured.

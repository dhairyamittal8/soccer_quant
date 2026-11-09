# ArbForge: paper-trading arbitrage and +EV research

ArbForge finds soccer arbitrage and +EV prices, sizes them for a notional
$100 bankroll, and logs every flag to an append-only paper ledger, along
with its closing line and result. **It never places bets.** The hard rules
are in [`CLAUDE.md`](../CLAUDE.md). Third-party library boundaries are in
[ADR-0016](adr/0016-third-party-betting-libraries.md).

## How it decides what to trust

Nothing is "good" until a walk-forward backtest says so. Every strategy has
to pass **all** of the following gate checks before its flags are treated as
actionable:

| Check | Meaning |
|---|---|
| `beats_constant_log_loss` | Better probabilities than the training-rate baseline, on identical rows |
| `beats_constant_majority_folds` | …on most seasons, not one lucky season |
| `enough_bets` | At least 100 paper bets in the replay |
| `positive_clv` | Mean closing-line value against Pinnacle's no-vig close is > 0 |
| `clv_significant` | …and significant at α / trials (Bonferroni). Trials = this run's strategies plus every distinct strategy/code version any earlier real-data run evaluated (`backtest_trials`, append-only) |
| `beats_naive_betting_roi` | ROI above "flat-stake the Pinnacle favourite at the best price" |

Synthetic data can never pass or be recorded. The backtest report also
shows ROI at 2% slippage, book softness, and a Monte Carlo risk-of-ruin
under the *market-true* assumption (the Pinnacle close as the truth).

## Feature map

| Area | Module | What it does |
|---|---|---|
| Odds feed | `arbforge/fetcher` | The Odds API v4 (free `events`, odds, scores); credit tracking with a hard reserve stop; credit-aware planner (closing sweeps first); cron-safe `due`; strict response contract + fixture recorder |
| Store | `arbforge/db.py` | SQLite; the paper ledger is append-only, enforced by triggers |
| Scanner | `arbforge/scanner` | Fresh, complete books only (1X2 incl. Draw, O/U, BTTS); cross-book arbs after vig, re-checked after stake rounding; +EV vs Shin-devigged Pinnacle (or a leave-one-out median); sharp-move / stale-line tagging; exchange commission → effective odds; palpable-error / implausible-EV guard; per-fixture exposure cap |
| Sizing | `arbforge/sizing` | 0.25 Kelly (`risk.staking`), 5% cap, step rounding, min bet; arb leg sizing; fixture cap; drawdown circuit breaker (+EV staked 0 while >30% below peak, 14-day cooldown; same rule in the backtest) |
| Paper ledger | `arbforge/paper` | Logs every flag (stake 0 if unstaked or suspect); closing lines (net of commission); settlement (h2h, totals incl. pushes, BTTS); summary, attribution, CSV export |
| Models | `arbforge/models` | Elo (self-updating, and nested-tuned `elo_tuned`), Poisson, Dixon-Coles, LightGBM (repo models), market-anchored `blend_<model>`, Platt `calibrated_<model>`, O/U 2.5 totals; season walk-forward with weekly blocks and leakage assertions; JSON prediction cache |
| Backtest | `arbforge/backtest` | Chronological replay with live sizing; CLV; bootstrap ROI CI; slippage stress; risk of ruin; book softness; historical arbs; trust gate |
| Reports | `arbforge/report.py`, `dashboard/` | Daily markdown report with a CLV drift alert; read-only localhost dashboard (live arbs/EV, P&L, reliability, CLV histogram, attribution, gates, decimal/American odds) |
| Integrations | `integrations/sportsbet`, `integrations/nautilus` | sports-betting bettors through our gate (optional extra); NautilusTrader backtest replay of the ledger (`arbforge verify`) |

## One-time setup

```bash
make install                  # includes the optional sports-betting extra
cp .env.example .env          # set SOCCER_QUANT_ARBFORGE__ODDS_API_KEY
```

## Prove the edge first

1. Download football-data.co.uk season CSVs, at least 3 seasons per league.
   For example `https://www.football-data.co.uk/mmz4281/2324/E0.csv`
   (E0 = EPL, SP1, D1, I1, F1), saved under `data/football_data/`.
2. Backtest and record the gate:

```bash
uv run python -m soccer_quant.arbforge.backtest --csv data/football_data/ --record
# options: --models elo,blend_dixon_coles,sportsbet_odds_comparison,...
#          --totals-models poisson,dixon_coles   --ruin-sims 500   --no-cache
#          --holdout-season 2025   (develop without the last season; no --record)
```

While iterating on models, pass `--holdout-season` so the most recent season
stays unseen, then run once without it (and with `--record`) for the verdict.
The report also breaks ROI/CLV down per league (segments under 30 bets are
starred) and shows how much of the price came from line shopping across
several books, which a single US book won't give you live.

The live scanner trusts +EV flags only after `consensus_ev` has a passing
gate row. Run the backtest with `--synthetic` for an offline smoke test
(never trusted).

## Daily paper loop

One cron line runs the whole loop: kickoff refresh from the free events
endpoint (every 6 hours), planned odds sweeps, scan and log, closing
lines, scores (only once a flagged match should be over, at most hourly per
league) and settlement.

```cron
*/5 * * * * cd /path/to/soccer_quant && uv run python -m soccer_quant.arbforge.fetcher tick >> data/tick.log 2>&1
```

Add `... arbforge report` once a day.

### Running it in the cloud instead (no machine of yours needed)

A scheduled task can start a fresh Claude Code cloud session every hour in
the `soccer_quant` environment (its network allows only the Odds API and
football-data.co.uk, and its proxy injects your Odds API key into the
`x-api-key` header, so the key is never in code, files or chat). Each run
executes `scripts/arbforge_cloud_tick.sh`: it restores the paper ledger from
the `arbforge-ledger` branch (`ledger.sql`, SQL text), runs one
`fetcher tick` with `CLOSING_LEAD_MINUTES=65` (so an hourly run never misses
a closing sweep), writes the daily report, and pushes the ledger back.
`arbforge dump --file` / `arbforge restore --file` move the ledger in and out. Each step also has its own
command:

| Step | Command | Credits |
|---|---|---|
| What's missing? (key, data, gate, credits, hosts) | `uv run python -m soccer_quant.arbforge doctor --network` | 0 |
| Estimate cost | `uv run python -m soccer_quant.arbforge.fetcher cost` | 0 |
| Refresh kickoff times | `... arbforge.fetcher events` | 0 (free endpoint) |
| See the budgeted schedule | `... arbforge.fetcher plan` | 0 |
| **Whole loop on autopilot (cron every 5 min)** | `... arbforge.fetcher tick` | planned sweeps + ~2 per league when results are due |
| Automate odds pulls (cron every 5 min) | `... arbforge.fetcher due` | planned sweeps only |
| Manual odds sweep | `... arbforge.fetcher odds` | ~12 per sweep |
| Scan and log flags | `uv run python -m soccer_quant.arbforge scan` | 0 |
| Record closing lines (after kickoff) | `... arbforge close` | 0 |
| Pull final scores | `... arbforge.fetcher scores` | ~2 per league |
| Settle | `... arbforge settle` | 0 |
| Fix a wrong settlement (new row, original kept) | `... arbforge correct --bet-id N --result loss --reason "90 min was 1-1"` | 0 |
| Summary + attribution | `... arbforge summary` | 0 |
| Daily report + CLV drift alert | `... arbforge report` → `data/reports/YYYY-MM-DD.md` | 0 |
| Export ledger | `... arbforge export` → `data/exports/ledger.csv` | 0 |
| Cross-check in NautilusTrader | `... arbforge verify` | 0 |
| Dashboard | `uv run python -m soccer_quant.arbforge.dashboard` → http://127.0.0.1:8765 | 0 |
| Record a real API fixture | `... arbforge.fetcher record` | one odds sweep |

The free Odds API tier is about 500 credits a month. The fetcher
hard-stops below `min_credits_reserve` (50), and the planner spends credits
on closing lines first.

## Third-party integrations (ADR-0016)

| Library | How it's used | What is banned |
|---|---|---|
| sports-betting (optional extra) | `--models sportsbet_odds_comparison,sportsbet_classifier`, run through our walk-forward and gate | `sportsbet.execution` / `.mcp` / `.cli` (real sportsbook automation), its `[execution]` extra, loading pickles |
| NautilusTrader | `arbforge verify`: every staked paper bet is replayed as a BACK order through `BacktestEngine`, and fills and P&L must match the ledger | `nautilus_trader.adapters` (Betfair etc.), `nautilus_trader.live` |
| WagerBrain | Not installed. Its correct odds math is ported to `arbforge/oddsmath.py` | importing it. Its Kelly is sign-flipped |

`make lint` enforces these via `scripts/check_third_party_boundaries.py`.

## Configuration (env `SOCCER_QUANT_ARBFORGE__<NAME>`)

Key settings: `BANKROLL` (100), `KELLY_FRACTION` (0.25), `MAX_BET_FRACTION`
(0.05), `MAX_FIXTURE_FRACTION` (0.10), `ARB_MAX_FRACTION` (0.10), `MIN_BET` (1.00),
`STAKE_STEP` (0.50), `MIN_EV` (0.02), `MIN_ARB_MARGIN` (0.005), `DRAWDOWN_HALT_FRACTION` (0.30) and `DRAWDOWN_HALT_DAYS` (14): circuit breaker,
`MAX_PLAUSIBLE_EV` (0.25), `PALPABLE_DEVIATION` (0.30), `MARKETS`
(`["h2h","totals"]`, add `"btts"`), `BETTABLE_BOOKS` / `SHARP_BOOKS`,
`COMMISSIONS`, `MAX_QUOTE_AGE_MINUTES` (30), `MIN_CREDITS_RESERVE` (50),
`DB_PATH`. See `src/soccer_quant/arbforge/config.py`.

## Known limits

- Bettable books are US; Pinnacle is reference only. Without Pinnacle the
  consensus is a leave-one-out median of soft books, which is weaker, and is
  labelled as such.
- The Odds API fixtures were hand-built in the v4 shape, because the build
  sandbox couldn't reach the API. Run `fetcher record` once a key is set.
- football-data.co.uk has no BTTS odds, so BTTS is live-only (not backtested).
- Nautilus doesn't settle sports outcomes in a backtest. `verify` applies the
  ledger's recorded results to Nautilus's fills.
- The backtest gate is computed on football-data.co.uk's UK books, while
  live betting uses US books. A pass is evidence about the method, not a
  guarantee for US prices. Live sharp CLV is the confirmation that counts.
- Settlement uses the score The Odds API reports. For cup knockouts that
  may include extra time, while 1X2 bets settle on 90 minutes. Treat
  Champions League knockout settlements as provisional and check them.
- Elo and LightGBM features are as-of each match's kickoff; Poisson and
  Dixon-Coles refit as-of each weekly block's start. Both are leakage-free,
  but the decision times differ slightly.
- Quarter totals lines (2.25, 2.75) are never flagged (half-win/half-loss
  settlement isn't modelled).
- On $100 with a $1 minimum bet, many small edges and arbs size to $0 or die
  after rounding. They are still logged (stake 0) so their CLV is measured.

# SQL analytics layer

DuckDB queries over the walk-forward study. `soccer_quant.analytics` builds the
tables from the study's in-memory DataFrame, loads them, runs these files and
checks every result against the study's own pandas/NumPy code.

```bash
make analytics                                   # cached study -> DuckDB -> validate
uv run python -m soccer_quant.analytics \
    --db data/analytics.duckdb --out reports/analytics
duckdb data/analytics.duckdb < sql/30_strategy_performance.sql
```

| File | What it is |
|---|---|
| `00_schema.sql` | The six tables, their keys and CHECK constraints |
| `10_team_form.sql` | Rolling 5- and 10-match form per (match, team), point in time |
| `20_market_spreads_clv.sql` | Model vs market spreads, line moves and CLV per (match, model, selection) |
| `30_strategy_performance.sql` | ROI, win rate, CLV and drawdown by league, season and stake bucket |

## Tables

| Table | Grain | Built from |
|---|---|---|
| `leagues` | league | `research.football_data.LEAGUES` |
| `matches` | match | the study table's facts: teams, date, goals, shots, result |
| `odds_snapshots` | (match, source, snapshot, market, selection) | every price column: Pinnacle and Betfair Exchange open/close, best of six books, best live book, market average, Pinnacle O/U 2.5; with Shin fair probabilities where the study has them |
| `pre_match_ratings` | match | `elo_home/away/diff`, Dixon-Coles `dc_lam/dc_mu` |
| `model_predictions` | (match, model) | `elo_`, `dc_`, `gbm_`, `ens_`, `lp_`, `cx_` H/D/A (and O/U where present) |
| `backtest_bets` | bet | `research.betting.select_bets` output per strategy, plus the per-bet Kelly stake |

`match_id` is `core.identifiers.derive_canonical_id(FIXTURE, league, season,
date, home, away)`, the platform's own deterministic ID, so bets join to
matches without a lookup table.

## Point in time

`10_team_form.sql` windows end at `1 PRECEDING`: a team's form on a match
uses only its earlier matches. The loader refuses data where a team plays
twice on one date, so "earlier row" always means "earlier date". The unit
tests rewrite every result after a cutoff and check that no form row up to
the cutoff moves. Elo deltas compare pre-match ratings, which the study
computes from earlier results only.

## Kelly stakes

`research.betting.kelly_path` returns one bankroll per day. The loader replays
the same loop (25% `FractionalKelly`, stake capped at 2% of that morning's
bankroll, every bet on a day sized off the same morning) and stores each
bet's stake, so `backtest_bets` reconciles to `kelly_path` exactly. The tests
pin this.

## Validation

`soccer_quant.analytics.validate` compares, with the largest absolute
difference reported for each:

- rolling form against a pandas `groupby().shift(1).rolling()` reference
- Pinnacle overround against `football_data.overround`
- per-strategy ROI, win rate, mean CLV and beat-the-close rate against
  `betting.summarize`
- per-strategy Kelly max drawdown and final bankroll against
  `betting.path_metrics(betting.kelly_path(...))`

CLV here is the study's definition, `price x Pinnacle fair closing
probability - 1`. `pricing.clv` measures it against the same book's closing
price instead; the two answer different questions.

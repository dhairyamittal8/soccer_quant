# ADR-0017: ArbForge trust gate, market-anchored models, and credit planning

- Status: Accepted
- Date: 2026-11-06
- Related: ADR-0004 (fractional Kelly), ADR-0016 (third-party libraries), `CLAUDE.md` rules 3, 5, 8

## Context

ArbForge must prove an edge on paper before anything is trusted (CLAUDE.md
rule 3), on a $100 bankroll and a free API budget of about 500 credits a
month. On synthetic data, stand-alone models (Elo, Poisson, Dixon-Coles,
LightGBM) beat a constant baseline on log loss but **lost money and had
negative CLV** against soft-book prices, while the market itself (Pinnacle)
was the best forecaster. Many strategies are tested in each run, so some
will look good by luck.

## Decisions

1. **The gate requires significance, not just sign.** On top of beating the
   constant baseline (pooled and on most folds), at least 100 bets, positive
   mean CLV and beating a naive betting baseline, mean CLV must be
   significantly > 0 by a one-sided t-test at α / trials, where *trials* is
   every strategy evaluated in the same run plus every distinct
   (strategy, code) version evaluated by any earlier real-data run, kept in
   the append-only `backtest_trials` table (Bonferroni). Re-running until
   something passes only raises the bar. Synthetic data can never pass.
2. **CLV is judged against the sharp close.** The backtest's CLV is EV at the
   Pinnacle no-vig close (`p_close · price − 1`). The ledger reports this
   "sharp CLV" next to price CLV, so live and backtest are comparable.
3. **Models are anchored to the market.** `blend_<model>` pools a model with
   Pinnacle log-linearly (`p ∝ p_model^a · p_market^b`), with (a, b) fit by
   MLE only on the base model's out-of-sample predictions from earlier
   blocks, plus a warm-up on the last training season run on a separate
   instance. `calibrated_<model>` applies multiclass Platt scaling on the
   same rows. With no evidence the blend is the market, and the calibrator
   is the raw model. Rationale: a modest model can only add value at the
   margin of a sharp market.
4. **Honest risk reporting.** The backtest shows ROI at 2% slippage, book
   softness against the sharp close, and Monte Carlo risk of ruin (via
   `risk.simulation`) under both model-true and market-true outcome draws.
5. **Credits go to closing lines first.** The planner schedules a closing
   sweep per kickoff cluster before any prematch sweep, and drops prematch
   sweeps first when the budget is short. Planned times are deterministic and
   each fetch has a deadline, so a cron-driven `due` runs each fetch exactly
   once (a bug where late prematch sweeps repeated every tick was found and
   fixed).
6. **Guards before stakes.** Arb legs far off consensus (likely palpable
   errors, which books void) and implausibly high EV are logged as SUSPECT
   with stake 0. Combined +EV exposure per fixture is capped (10% of the
   bankroll, open positions included). Exchange prices are converted to
   net-of-commission odds before any maths.

7. **How the market baseline in CLAUDE.md rule 3 is enforced.** The gate
   doesn't require beating Pinnacle's log loss outright (it's reported).
   It requires betting edge *against* the market instead: mean sharp CLV
   significantly > 0 (Bonferroni) and ROI above a naive market-favourite
   strategy. Beating a sharp market's overall log loss is neither necessary
   nor realistic for a strategy that only bets where it disagrees.
8. **Independent review.** An adversarial review of this code found and
   fixed: unchanged re-sighted prices treated as stale (now
   `quote_observations`, schema v2), fixture-cap netting and suspect bets
   consuming room, the static bankroll in live sizing, prematch sweeps
   re-running after each kickoff, backtest bets sized on results still in
   play (now concurrency windows plus a 50% open-exposure cap), stale-line
   move timing, and quarter-line settlement. A second review found and
   fixed: banned-submodule imports the boundary checker missed (from-imports
   in tests, dynamic and aliased forms), Covid-restart season labels, price
   changes dropped when `last_update` didn't move (schema v3), a credit
   reserve a fresh process could overspend, httpx logging the key at INFO,
   and a dashboard open to DNS rebinding.

## Consequences

- Passing the gate is deliberately hard. Expect most strategies to fail on
  real data until the paper ledger has hundreds of bets with sharp CLV
  significantly above zero.
- Everything that can't be measured is still logged with stake 0, so CLV
  evidence accumulates without risking the paper bankroll on doubtful
  flags.

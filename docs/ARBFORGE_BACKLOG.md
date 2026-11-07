# ArbForge overnight backlog

Autonomous build window: 2026-11-06 16:08 UTC to about 03:30 UTC (09:00 IST).
The rules in `CLAUDE.md` always apply: paper only, no sportsbook automation,
and the backtest gate decides what is trusted. Network: since 01:40 UTC this
session runs on the personal `soccer_quant` cloud environment, which allows
only api.the-odds-api.com and (www.)football-data.co.uk.

| # | Item | Status |
|---|---|---|
| 1 | End-to-end integration test: fake fetch → scan → log → close → scores → settle → verify | done |
| 2 | Market-anchored blend model (logit pooling of model + Pinnacle, weight fit on training folds only) | done |
| 3 | Calibration layer (Platt, fit on an inner training slice only) for any model | done |
| 4 | Over/Under 2.5 in walk-forward + replay (scoreline models give P(over)) | done |
| 5 | Gate: multiple-testing awareness (trial count, Bonferroni-style CLV t-test) | done |
| 6 | Stale-line / steam detection from stored snapshots (soft book lagging a Pinnacle move) | done |
| 7 | Fixture exposure cap across simultaneous flags (risk.gate FixtureCorrelationLimit) | done |
| 8 | Credit-aware fetch planner (sweeps + closing-line captures before kickoffs) | done |
| 9 | Dashboard: reliability chart and CLV distribution | done |
| 10 | Strategy attribution in summary/dashboard (by kind, consensus source, steam/stale) | done |
| 11 | Exchange commission support (effective odds for exchange books in arb + EV) | done |
| 12 | `arbforge report`: dated markdown daily report (ledger, CLV, gates, credits) | done |
| 34 | Settlement corrections as new rows (`arbforge correct`, `effective_settlements` view) | done |
| 35 | Third independent review round (code since round 2) | done |
| 36 | Per-season (walk-forward fold) ROI/CLV per strategy with losing-fold count | done |
| 37 | Drawdown circuit breaker (live scanner + backtest replay, cooldown) | done |
| 38 | Dashboard readiness panel (doctor checks) + circuit-breaker banner | done |
| 39 | `fetcher tick`: whole paper loop in one cron command, credit-aware scores | done |
| 40 | `tick` refreshes kickoffs from the free events endpoint every 6h | done |
| 41 | Fourth independent review round (code since round 3) | done |
| 42 | First REAL-data backtest (football-data.co.uk, 5 leagues x 2021-22..2024-25) | done |
| 43 | Long-history real backtest (2014-15..2024-25, 9 test seasons) | done |
| 13 | Rolling CLV drift monitor (alert when recent CLV turns negative) | done |
| 14 | Palpable-error guard: arb/EV legs far off consensus are flagged suspect (books void obvious errors) | done |
| 15 | Backtest slippage stress (price worse by x% at placement) | done |
| 16 | Monte Carlo risk-of-ruin of the current staking on bootstrapped paper/backtest bets | done |
| 17 | Per-book softness ranking (where edges come from) in backtest + ledger | done |
| 18 | Nested walk-forward tuning of Elo K / home advantage | done |
| 19 | BTTS market: scanner outcomes Yes/No + scoreline-model P(BTTS) in walk-forward/replay (when data has it) | done (live only) |
| 20 | `arbforge export`: CSV export of ledger (+ closing, settlement) for analysis | done |
| 21 | Backtest prediction cache keyed by data hash (fast reruns) | done |
| 22 | Docs overhaul: ARBFORGE.md feature map + README section | done |
| 23 | Odds API response contract (pydantic) + sanitized fixture recorder for when the host is reachable | done |
| 24 | Ledger sharp CLV (EV at Pinnacle no-vig close) alongside price CLV | done |
| 25 | Quote index + scan performance benchmark on a large DB | done (no change needed) |
| 26 | CLI-level integration test: events -> plan -> due -> scan -> close -> scores -> settle -> report | done |
| 27 | Dashboard: credits/plan panel + CLV significance per gate | done |
| 28 | Per-league ROI/CLV breakdown in the backtest report (small segments flagged) | done |
| 29 | Line-shopping value: mean best price vs median soft book per strategy | done |
| 30 | Final holdout season (`--holdout-season`): excluded from development runs | done |
| 31 | Second independent review round (fetcher, db, models, dashboard, integrations) | done |
| 32 | Persistent Bonferroni trial ledger across runs (`backtest_trials`) | done |
| 33 | `arbforge doctor`: one-command readiness check (key set, schema, network hosts, data, gate, credits) | done |

## Morning summary (03:35 UTC, 2026-11-07)

**State:** branch `arbforge`, all work committed and pushed; `make check`
green (1975 passed, 4 skipped). 42 backlog items done.

**Built overnight (items 28-42, on top of 1-27):**
- Backtest honesty: per-league and per-season ROI/CLV with losing-fold counts,
  line-shopping value, `--holdout-season`, a persistent Bonferroni trial
  ledger (every strategy, code + settings version and data subset ever
  tried counts), and `--record` refusals (synthetic data, holdout, weakened
  gate, CSVs mixing synthetic and real rows).
- Ledger: settlement corrections as new rows (`arbforge correct`), shown in
  every reader and the export.
- Risk: drawdown circuit breaker (+EV staked 0 while >30% below peak,
  14-day cooldown), identical in the live scanner and both backtest replays.
- Operations: `arbforge doctor [--network]` (read-only readiness check, also
  a dashboard panel) and `fetcher tick` (the whole paper loop from one cron
  line: free kickoff refresh, planned odds sweeps, scan, closing lines,
  scores only when due with a 6-try cap, settle; locked against overlap).

**Independent reviews:** four rounds (two before midnight, two after) found
24 confirmed bugs, all fixed with regression tests. The most serious:
team renames turning winning bets into losses; a single synthetic-marked CSV
row disabling the trial ledger; overlapping ticks writing duplicate rows into
the append-only ledger; the settlements view being re-created on every
connect (concurrent crashes); a 14-day halt tripped by an arb's settlement
order; a never-completed match burning 2 credits an hour.

**Real data (first time):** see #42. Nothing passes the gate, so every live
flag is untrusted, which is the correct outcome. Pinnacle is the best
forecaster. Stand-alone models lose (ROI -11% to -32%, negative CLV). The
market-blended models are the only promising strategy (154 bets, ROI +7.5%,
CLV +0.2%, not significant). The Over/Under consensus +12.7% CLV is very
likely an artifact of football-data's `Max` column.
Longer history (2014-15 to 2024-25, 19,837 matches, 16,166 test rows over
9 test seasons, Bonferroni trials = 20): **four strategies pass every gate
check** and are recorded as passing in this container's DB:
consensus_ev (813 bets, ROI +7.4% [90% CI +1.2%, +13.9%], +5.3% at 2%
slippage, CLV +5.6%, beat close 78%, max DD 19%), blend_elo and
blend_dixon_coles (~1,107 bets, ROI +4.0% [-0.4%, +8.5%], CLV +4.1%, max DD
45%), totals_consensus_ev (330 bets, ROI +19.2%, CLV +5.9%). Stand-alone
models still fail (negative CLV, 86-95% drawdowns). Historical soft-book
arbs: 394 of 16,166 matches, 7 alive after rounding.
Caveats (read before trusting): (1) most of the edge is line shopping across
five UK books priced days before kickoff (+6-8% over the median book); one
or two US books live will give much less, and soft books limit winners;
(2) totals_consensus_ev bets football-data's `Max` column, a best price
across many books rather than one bettable book, so its pass is suspect;
(3) the 2-season run (#42) did not pass, so the result depends on older
seasons. Live sharp CLV on US books is the confirmation that counts.

**What you still need to do (on your machine; this container is temporary):**
1. `.env`: `SOCCER_QUANT_ARBFORGE__ODDS_API_KEY=...` (The Odds API takes the
   key only as a URL parameter, so the cloud credential feature can't hold
   it, and it must never be pasted into chat or committed).
2. Download the same football-data CSVs into `data/football_data/` (the loop
   in #42; follow redirects) and run
   `uv run python -m soccer_quant.arbforge.backtest --csv data/football_data/ --record`.
3. `uv run python -m soccer_quant.arbforge doctor --network` until it shows
   no FAIL.
4. Cron: `*/5 * * * * cd /path/to/soccer_quant && uv run python -m soccer_quant.arbforge.fetcher tick >> data/tick.log 2>&1`,
   plus `arbforge report` once a day. Paper only: nothing is ever placed.

## Log
- 16:09 UTC: #1 end-to-end integration test (tests/integration/arbforge) green.
- 16:11 UTC: #2 blend_<model> (log-linear pooling with Pinnacle, weights MLE on OOS preds only). Synthetic: blend_elo CLV -1.08% -> +1.32%, ROI -18% -> -1.4%; blend_dixon_coles CLV +2.10%. Still can't beat a near-truth synthetic market (expected).
- 16:14 UTC: #3 calibrated_<model> (multiclass Platt: temperature + class biases, OOS-only fit). Synthetic: DC ECE 0.043->0.016, logloss 1.045->1.036, but standalone betting still loses: calibration alone is not edge; the market blend is what helps.
- 16:26 UTC: #4 Over/Under 2.5: totals walk-forward (constant/market/poisson/dixon_coles), replay on bet365 + best-price, CLV vs Pinnacle close, gated as totals_*. Synthetic: totals_consensus_ev 266 bets, +3.5% CLV, all checks met (still never trusted: synthetic). Scoreline models -1.2% CLV.
- 16:28 UTC: #5 gate check clv_significant: one-sided t-test of mean CLV > 0 at alpha/trials (every strategy in a run is a trial).
- 16:29 UTC: #6 scanner/movement: Pinnacle no-vig moves >= 2pp within 6h; EV flags tagged with the move and 'stale soft line' when the book's quote predates it. Shown in ledger reason + dashboard 'Sharp move' column.
- 16:33 UTC: #7 per-fixture +EV exposure cap (default 10% of bankroll, open ledger exposure included, arbs excluded as hedged), applied in scan in EV order.
- 16:35 UTC: #8 fetcher `events` (free endpoint), `plan` (closing sweeps per kickoff cluster first, prematch dropped first under budget), `due` (cron-safe, runs each planned fetch once).
- 16:43 UTC: #9 dashboard reliability (ledger fair prob vs win rate, sized by n) + CLV histogram (beat-close share). Added backlog #10-#13.
- 16:44 UTC: #10 attribution by kind / consensus source / steam tag in `arbforge summary` and a dashboard table.
- 16:46 UTC: #11 exchange commission: bettable exchange prices converted to net-of-commission odds before arb/EV; closing lines on the same basis.
- 16:47 UTC: #12+#13 `arbforge report` -> data/reports/YYYY-MM-DD.md with warnings (small sample, missing closes, no trusted strategy, CLV drift ALERT; exit code 2 on alert).
- 16:50 UTC: #14 palpable guard: arb legs >30% below median implied prob and EV >25% are SUSPECT: logged untrusted with stake 0, tagged on dashboard.
- 16:54 UTC: #15 roi@2%slip column; #16 Monte Carlo (risk.simulation) model-true vs market-true (Pinnacle close as truth): synthetic totals_poisson P(lose half) 0% if you believe the model, 65% if the market is right.
- 16:55 UTC: #17 book softness ranking vs Pinnacle no-vig close in backtest report; book:<name> attribution segment in ledger.
- 16:56 UTC: #18 elo_tuned: nested (inner fold = last training season) grid over K/HFA/carryover. Synthetic: ~equal to default Elo (defaults were already reasonable; no overfitting).
- 17:05 UTC: #20 `arbforge export` -> data/exports/ledger.csv (flag + close + CLV + settlement per bet).
- 17:07 UTC: #19 BTTS in scanner (arbs/EV/steam) + settlement; enable via SOCCER_QUANT_ARBFORGE__MARKETS. No backtest: football-data CSVs carry no BTTS odds.
- 17:09 UTC: #21 JSON walk-forward cache (data/cache) keyed by data + names + folds + model source code; --no-cache; off for synthetic.
- 17:10 UTC: #23 fetcher/contract (strict v4 schema for drift detection) + `fetcher record` (saves real responses as fixtures, refuses if the key appears).
- 17:10 UTC: #22 ARBFORGE.md rewritten (gate, feature map, loop, config, limits) + README section.
- 17:11 UTC: #24 sharp CLV (EV at Pinnacle no-vig close) in summary/report/dashboard: same definition as the backtest gate.
- 17:13 UTC: #25 benchmark 140k quotes: scan 0.44s, dashboard state 0.49s; no index needed. #26 CLI cron-chain test FOUND A REAL BUG: late prematch sweeps were planned at 'now', so `due` would re-run them every cron tick (burning credits). Fixed with deterministic planned times + deadlines; regression test added.
- 17:14 UTC: #27 dashboard fetch-plan panel (next sweeps, credits, budget, drops) + CLV p/alpha per gate.
- 17:46 UTC: independent review found 8 confirmed bugs, all fixed with regression tests: (1) unchanged prices treated as stale -> quote_observations / schema v2 + pulled-market detection; (2) fixture cap netting; (3) suspect bets ate room; (4) prematch re-runs after kickoffs + budget double count; (5) backtest sized on in-play results -> concurrency windows + 50% open cap; (6) steam move time; (7) static bankroll -> live bankroll; (8) quarter lines. Plus: cache key covers de-vig code, failed sweeps retried, one open position per selection.
- 18:05 UTC: #28 per-league breakdown + #29 line-shopping value. Synthetic: elo loses in both leagues; consensus_ev +6.6% ROI in E0 but -14% in SP1 with similar CLV (variance, n~35 each); line shopping supplies +4-7% of price, which a single US book won't give live.
- 18:12 UTC: #30 `--holdout-season Y` withholds seasons >= Y (and refuses --record), so the final season is evaluated once.
- 18:27 UTC: #31 review round 2 found 6 confirmed bugs, all fixed with regression tests: (1) boundary checker missed `from nautilus_trader import live` in tests/ (dedupe hid it) plus dynamic forms (`__import__` fromlist, relative `import_module`, aliases, `pkgutil.resolve_name`, `runpy`, `getattr`); non-literal dynamic imports are now rejected; (2) 2019-20 Covid-restart matches labelled season 2020 -> seasons from each league's calendar (summer break >= 35 days); (3) a price change with unchanged `last_update` was dropped -> schema v3, price in the quote key (table rebuilt, ids kept); (4) credit reserve: fresh process ignored the DB's remaining credits, guard ignored the next call's cost, `record` didn't log its spend; (5) httpx INFO logs would print the key URL -> capped at WARNING; (6) dashboard served any Host (DNS rebinding) -> 403. Also: CSV-injection guard in export, markdown escaping in the report, event name corrections applied, `--record` refuses a weakened gate (`--min-bets` < 100, `--min-train-seasons` < 2), cache key includes core/feature_store code and library versions, `inf` credit header ignored.
- Nautilus 28-bit ids: a collision now raises instead of merging selections. Then fixed too: CSVs decode UTF-8 first (latin-1 fallback), so accented names match across seasons; synthetic-generator CSVs carry a marker column, and `--csv` on them runs as synthetic and refuses `--record`.
- 18:58 UTC: #32 every non-synthetic backtest run logs its strategies + a code fingerprint (models, replay, gate, sizing) to append-only `backtest_trials`; the gate's Bonferroni count = this run + distinct earlier (strategy, code) versions. Identical re-runs add nothing; any model or staking tweak is a new trial forever.
- 19:12 UTC: #33 `arbforge doctor [--network]`: read-only readiness check with the fix for each problem; exit 1 on any FAIL. In this sandbox: key empty, no CSVs, both data hosts refused by the proxy.
- 19:50 UTC: #34 CLAUDE.md rule 2 said 'corrections are new rows' but there was no way to correct. Added the append-only `bet_settlement_corrections` table and the `effective_settlements` view (latest correction wins; the original row stays), used by every reader (summary, attribution, export, report, dashboard, scanner bankroll and exposure, Nautilus verify, doctor). `arbforge correct` requires a reason and recomputes P&L from the logged stake and price.
- 20:20 UTC: #35 review round 3 found 3 confirmed bugs, fixed with regression tests: (1) HIGH: applying team-name corrections to `events` made `settle` book winning bets as losses (outcome is stored as flagged) -> names kept from first sighting, and an h2h outcome matching neither team nor Draw stays unsettled instead of becoming a loss; (2) HIGH: one CSV row with the synthetic marker exempted a real-data run from the trial ledger -> only parsed marked rows count and mixed marked/real input is refused; (3) settings (`min_ev`, Kelly, caps...), fold options, config.py/oddsmath.py and the data subset weren't part of a trial's identity -> all are now. Minor: `doctor` is now truly read-only (opens the DB read-only, never creates or migrates it, reports old or unknown schema versions without a traceback); the export shows original result, correction time and reason; markdown escaping covers links and backticks; the boundary checker also rejects exec/eval/compile, getattr or subscript lookups of importers and importer aliases, and no longer flags a project method named `resolve_name`. Known limit (documented, not fixed): loading a module from a file path (`spec_from_file_location` + `exec_module`) isn't detected; the boundary is a guard against accidents, not an adversary.
- 20:40 UTC: #36 per-season ROI/CLV per strategy (1X2 and totals) with `losing k/n`; per-league lines got the same count. Synthetic: elo made 298 bets in 2021 and only 2 in 2022 (bankroll drawn down until stakes fell below the $1 minimum); consensus_ev +1% then -9% with steady +3.3% CLV (variance).
- 21:33 UTC: #37 drawdown circuit breaker in `sizing/breaker.py`: +EV flags staked 0 while the bankroll is >30% below its peak; a 14-day cooldown then resets the peak (a halt that never lifted would freeze the paper bankroll forever: no stakes, no P&L). Same rule in the scanner (from `effective_settlements`, so corrections count), the daily report (warning) and the backtest replay (`halted=N` column), so live and backtest agree.
- 22:30 UTC: #38 dashboard shows the doctor checks (no CSV parsing, no network on refresh) under the KPIs and a banner while the circuit breaker is on. Checked in Chromium (Playwright): renders, no console errors.
- 23:12 UTC: #39 `fetcher tick` = due -> scan + log -> closing lines -> scores (2 credits/league, only when a flagged match kicked off >2.5h ago, <3 days, no result, not fetched in the last hour) -> settle. Cron line in ARBFORGE.md.
- 23:58 UTC: #40 `tick` calls the free events endpoint for any league not refreshed in 6h, so one cron line covers the whole loop (plus `arbforge report` daily).
- 00:22 UTC: #41 review round 4 found 7 confirmed bugs, all fixed with regression tests: (1) the breaker replayed a settlement batch bet by bet, so an arb whose losing leg had the lower id tripped a 14-day halt the net result never justified -> one step per settlement time; (2) re-creating the `effective_settlements` view on every connect raced (concurrent connects crashed, readers saw "no such table") -> re-created only when its SQL differs, under BEGIN IMMEDIATE; (3) two overlapping ticks could write a duplicate row into the append-only ledger and crash settling -> non-blocking tick lock, a UNIQUE index on (kind, group, book, outcome) with INSERT OR IGNORE, idempotent settle; (4) the totals backtest ignored the breaker -> same rule as 1X2; (5) a never-completed match cost 2 credits an hour for 3 days -> max 6 scores attempts per event, then reported as STUCK; (6) `scanner.__all__` named a removed function; (7) doctor's read-only URI broke on paths with '#', '?' or '%'. Minor: halted counts only include stakes the breaker removed; settle timestamps come after the scores fetch; an events-payload error no longer stops the tick. Known, documented: totals bets on matches without Pinnacle 1X2 odds show season '?' in the per-season table; a correction keeps its original settled_at, so it can change past halt windows.
- 02:18 UTC: #42 FIRST REAL-DATA RUN. The user asked me to do the setup steps. Network: a personal `soccer_quant` cloud environment now allows only api.the-odds-api.com, www.football-data.co.uk and football-data.co.uk (www redirects to the bare domain). Downloaded E0/SP1/D1/I1/F1 for 2021-22..2024-25 (7,156 matches), ran `backtest --csv data/football_data/ --record` (test folds 2023-24 and 2024-25, 3,504 matches). Gate: NOTHING passes, so every live flag stays untrusted, as designed. Highlights:
  - Pinnacle is the best forecaster (log loss 0.9586). Elo 0.984, LightGBM 0.992, Dixon-Coles 1.014, Poisson 1.095 (worse than the constant 1.078).
  - Stand-alone models bet against the market and lose: ROI -11% to -32%, CLV -3.6% to -4.6%, about 81% max drawdown; the breaker halted 138-196 flags each.
  - blend_elo / blend_dixon_coles: 154 bets, ROI +7.5% (90% CI -1.4% to +15.6%), CLV +0.21%, max drawdown 8%. They fail only `clv_significant`, and their predictions are essentially the market (log loss 0.9583).
  - consensus_ev: 3 staked bets (128 flags sized under the $1 minimum on a $100 bankroll).
  - totals_consensus_ev: 22 bets, CLV +12.7%. Implausibly high: very likely an artifact of football-data's `Max` column (best price across many books, including stale or outlier quotes). Treat as an artifact until a live ledger says otherwise.
  - Historical soft-book 1X2 arbs: 1 in 3,504 matches, 0 alive after rounding.
  - Book softness: Interwetten and bet365 had the most +EV prices vs the Pinnacle close, but every book's mean EV at close is -6% to -7.5%.
  - Found and fixed on real data: `doctor` crashed on a DB missing the `effective_settlements` view (now a WARN; any normal command re-creates it).
- 04:00 UTC: #43 long-history real backtest (9 test seasons): consensus_ev, blend_elo, blend_dixon_coles and totals_consensus_ev PASS the gate (Bonferroni 20). Caveats in the morning summary. Follow-up for the user to decide: drop `max` from SOFT_TOTALS_BOOKS so totals strategies bet only real books, then re-run.

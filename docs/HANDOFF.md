# Handoff: walk-forward study, team news and live board (December 2026)

Written at the end of a long working session, for whoever picks this up next (you,
a collaborator, or another AI assistant). It covers everything done in that session,
what the numbers say, what is unfinished, and what to do next.

## Where things are

- **Branch:** `research/walk-forward-study`, with a pull request open into `main`.
  Everything below is on that branch. Merge it when you are happy with it.
- **State:** green. `make check` passes (ruff, black, strict mypy, 1,648 tests,
  ~94-98% coverage; the Postgres integration suites run in CI). `make research`
  and `make live` both run end to end.
- **Licence and ownership:** MIT, © Dhairya Mittal. Every ADR and the architecture
  doc name Dhairya Mittal as owner; the earlier "rohil" attribution is gone. All
  commit history is under Dhairya's account.

## Commands

```bash
make install     # venv + dependencies + git hooks
make check       # what CI runs
make research    # full historical walk-forward study -> reports/RESULTS.md (about 4 min)
make report      # regenerate reports/ from the cached study in data/study.pkl
make live        # refresh today's data, price upcoming fixtures -> reports/live/board.md
make dashboard   # terminal paper-trading dashboard (replayed odds)
uv run python -m soccer_quant.research.team_news   # download API-Football injury lists
```

## What was built, in order

1. **Speed fixes in the core models.** `models.dixon_coles.fit` and
   `models.ensemble.fit` now optimise vectorised likelihoods with exact analytic
   gradients (L-BFGS-B). Same optima, pinned by tests to the original scalar
   implementations; Dixon-Coles ~80x faster, ensemble ~40x.
2. **`soccer_quant.research`: the walk-forward study** (`study.py`, `walkforward.py`,
   `stacking.py`, `evaluation.py`, `betting.py`, `report.py`, `football_data.py`).
   50,808 real matches, 10 leagues (top two divisions of England, Spain, Germany,
   Italy, France), 2012-13 to 2024-25, from football-data.co.uk. Every decision was
   made on 2016-19 validation; 2019-25 (22,956 matches) was scored once.
3. **`models.ensemble.log_pool`**: logarithmic opinion pooling. The original M10
   linear stacker could not reproduce any of its own inputs and scored worse than the
   bookmaker it was given. See ADR-0016.
4. **Closing-line challenge**: the ensemble given Pinnacle's *closing* price plus
   every model; it ties the close in every split.
5. **`research.team_news`**: API-Football injury/suspension lists, a ridge model of
   the line move (closing minus opening log-odds), a cached rate-limited client that
   stops at the first API error, and cross-provider team-name matching.
6. **`research.live` + `research.odds_api`**: the live board (see below).
7. Housekeeping: README rewritten around results; MIT licence; `Settings` gained
   optional `api_football_key` / `odds_api_key` fields (before this, any API key in
   `.env` crashed settings validation); `.env.example` documents both keys.

## Results (all out-of-sample)

Full tables: `reports/RESULTS.md` (historical) and `reports/live/board.md` after
`make live` (forward test).

| Finding | Number |
|:---|:---|
| Log-pool ensemble vs Pinnacle opening, 2019-25 | Δ log loss −0.02×10⁻³, CI [−0.33, +0.30]: a tie |
| Old M10 linear stacker vs Pinnacle opening | +12.1×10⁻³ (worse than its own input) |
| Closing price + every model vs Pinnacle closing | +0.16×10⁻³, CI spans zero: a tie |
| Team news vs Pinnacle opening, 2023-25 (4,608 matches) | −0.40×10⁻³, CI [−0.78, −0.05]; closes ~14% of the open→close gap |
| Line shopping vs Pinnacle fair, 2019-25 | 193 bets, 72.5% beat the close, CLV +4.9% [+3.0%, +6.7%] |
| Log-pool value bets, 2019-25 | 261 bets, 66% beat the close, CLV +3.0% [+1.5%, +4.5%] |
| Forward test 2025-26 (vs Betfair Exchange), line shopping | 9 bets, 78% beat the close, CLV +3.4% (CI spans zero) |
| Current season 2026-27 to date, line shopping | 9 bets, 78% beat the close, CLV +7.0% [+1.4%, +10.3%] |
| Forward test 2025-26, model-driven value bets | 42 bets, CLV −3.3%: **failed** |

What this means:

- Models built on results, shots and ratings carry **no information the sharp market
  lacks**. The ensemble learns to put ~all its weight on the market.
- The measurable edge is **execution** (line shopping against a sharp reference),
  which reproduces Kaunitz, Zhong & Kreiner (2017), arXiv:1710.02824. Flat-stake ROI
  is positive but not statistically significant; CLV is the evidence that counts.
- **Team news is the only signal so far that beats the opening line on accuracy**,
  but its predicted moves (~1 percentage point) are below the bookmaker margin, so
  it does not yet earn closing-line value on its own.
- Odds move ~2.5 percentage points between the pre-closing price and kickoff. Neither
  the models nor the other bookmakers' prices predict that move (correlation ~0.01).
  News does (correlation ~0.15).

## Live board (`make live`)

- Data, all free: football-data.co.uk current-season results and `fixtures.csv`
  (prices from ~10 books including **Betfair Exchange**, refreshed a few times a week,
  usually Fridays for the weekend); Fantasy Premier League API for live Premier League
  injuries with timestamps; optional The Odds API for real-time odds.
- Fair price = Betfair Exchange de-vigged pre-closing price, adjusted by the team-news
  line-move model (Premier League, next 7 days). Value rule = best bookmaker price
  beats fair by >6%, odds ≤5, price ≤1.25x Betfair's (palpable-error filter), 25%
  Kelly capped at 2% of a 1,000 bankroll.
- Pinnacle disappeared from football-data.co.uk part-way through 2025-26; Betfair
  Exchange is in the files from 2024-25 onward and replaced it as the sharp reference.
- Output goes to `reports/live/` (git-ignored; it changes several times a week).

## Track record and scorecard

- `.github/workflows/live-board.yml` runs Fridays and Tuesdays at 18:17 UTC (and on
  demand from the Actions tab), archives the board in `track-record/<date>/`, then
  runs `python -m soccer_quant.research.track_record`, which grades every archived
  pick against results and Betfair's closing price in `track-record/SCORECARD.md`
  (CLV, beat-the-close rate, flat and Kelly profit). A pick on two boards counts
  once, at its first published price.
- Optional repository secret `SOCCER_QUANT_ODDS_API_KEY` gives the scheduled run
  real-time odds for the whole slate.

## Keys and accounts

- **API-Football** (dashboard.api-football.com): free plan, 100 requests/day, seasons
  2022-23 to 2024-25 only, no current season, no batch lookups. **The account was
  suspended** during the download, after ~33 requests (cause unknown; probably the key
  being used from a cloud server). The cached data (~54k injury records for the five
  top flights plus the Championship) lives only in that session's `data/api_football/`,
  which is git-ignored and **not** in the repo. To rebuild: get the account
  reinstated, put the key in `.env` as `SOCCER_QUANT_API_FOOTBALL_KEY=...`, and run
  `uv run python -m soccer_quant.research.team_news` (30 requests). **Reset the key**
  in the dashboard ("Reset my API-KEY"): it was used outside your own machine.
- **The Odds API** (the-odds-api.com): not set up yet. A free key in `.env` as
  `SOCCER_QUANT_ODDS_API_KEY=...` makes `make live` overlay real-time prices for the
  whole upcoming slate (about 20 credits per refresh, 500 free a month).
- **Firecrawl**: daily MCP credits ran out during research; not needed by the code.
- Never commit `.env`; it is git-ignored.

## Known gaps and caveats

1. ~~No end-to-end test for `research.live.build`~~: fixed,
   `tests/unit/research/test_live_end_to_end.py`.
2. ~~The live log pool was fit on one Betfair season and over-weighted Elo~~: fixed.
   It is now fit on 2016 onward with a "sharp" market input (Pinnacle before
   2025-26, Betfair Exchange after). On the 2025-26 forward test it went from
   +1.26e-3 log loss vs Betfair (worse) to -0.21e-3 [-1.14, +0.73] (a tie), and its
   value bets from -3.3% CLV to +0.1%. Still reference-only on the board: a tie is not
   an edge.
3. **Betting samples are small** (single-digit bets per season against Betfair).
   Soft books also limit winning accounts; treat ROI as an upper bound.
4. The board is thin midweek (`fixtures.csv` mostly lists the next round); The Odds
   API fixes that.
5. FPL team news covers the Premier League only, and its "missing/doubtful" mapping
   onto the API-Football-trained model is approximate.
6. `docs/HANDOFF_M14.md` (an older session note) is still cited by two ADRs, so it
   was left in place.

## Next steps, in order of value

1. **Done after this handoff:** the PR was merged, and `.github/workflows/live-board.yml`
   now runs the live board every Friday and Tuesday (18:17 UTC) on GitHub's free runners,
   committing each snapshot to `track-record/`. First entry: 2026-12-03. Check the
   Actions tab occasionally; if a run fails, "Run workflow" re-runs it by hand.
   The API-Football account is still **suspended**; its key was reset on 2026-12-03.
2. **Get a free The Odds API key**, for real-time odds on the full slate.
3. **Weight absences by player importance** (minutes, xG/xA, or market value).
   This is the most promising route toward matching the closing line, because news is
   what moves it. Sources to check: FBref, Understat (the repo has a provider), FPL
   player stats for the Premier League.
4. **Log odds over time.** Snapshot `fixtures.csv` / The Odds API several times
   before each matchday to build your own line-movement dataset.
5. Add the live end-to-end test (gap 1) and a GitHub Action that runs `make check`
   on every PR (CI exists; confirm it is enabled on the public repo).

## Research prompt (for Gemini Deep Research or similar)

The single prompt prepared during the session covers what moves football betting
lines between opening and close (with effect sizes), rating a team from its confirmed
starting XI, timestamped historical odds sources, and a student-budget data plan. Its
key question: *which free or cheap data sources would let a model predict the ~2.5
percentage point move between the pre-closing price and kickoff?* Feed the answer into
next step 3.

## Decisions worth knowing

- **Evidence standard (ADR-0016):** a model change counts only if it moves held-out
  numbers in `reports/RESULTS.md`, with confidence intervals, under the fixed
  validation/test split.
- **CLV over ROI** for judging bets: far less noisy.
- **Results-based models do not set the live fair price**; the sharp market does,
  adjusted by news. The models are kept for research and for reference.
- **The raw third-party data is never committed** (football-data.co.uk CSVs,
  API-Football responses); `make research` / `make live` re-download it.

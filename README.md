# soccer_quant

**A quantitative research and paper-trading platform for football betting markets,
tested walk-forward on 50,808 real matches against Pinnacle, the sharpest bookmaker
in the world.**

[![CI/CD](https://github.com/dhairyamittal8/soccer_quant/actions/workflows/ci-cd.yml/badge.svg)](https://github.com/dhairyamittal8/soccer_quant/actions/workflows/ci-cd.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![mypy strict](https://img.shields.io/badge/mypy-strict-2a6db2)
![tests](https://img.shields.io/badge/tests-1%2C600%2B-brightgreen)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow)](LICENSE)

Elo, Dixon-Coles, a Bayesian hierarchical model, LightGBM and a stacking ensemble feed a
pricing layer (Shin de-vigging, expected value, closing-line value), a risk layer
(fractional Kelly, Monte Carlo risk of ruin, VaR/CVaR, an independent risk gate) and an
event-driven paper-trading loop with a live terminal dashboard. Everything is
point-in-time correct, fully typed and reproducible with one command.

## Results

Ten leagues (top two divisions of England, Spain, Germany, Italy and France), 2012-13 to
2024-25. Models are refit as time advances and never see the match they are pricing.
Every modelling and strategy decision was made on 2016-19; the **22,956 matches of
2019-20 to 2024-25 were scored once, at the end.** Full write-up:
[`reports/RESULTS.md`](reports/RESULTS.md).

| Model (held-out 2019-25) | Log loss | RPS | Δ vs Pinnacle opening (×10⁻³, 95% CI) |
|:---|---:|---:|:---|
| Dixon-Coles (weekly refit) | 1.0383 | 0.2114 | +28.4 [+23.2, +34.5] |
| Elo | 1.0275 | 0.2103 | +17.6 [+15.3, +20.0] |
| Linear stacking (original M10) | 1.0220 | 0.2071 | +12.1 [+10.0, +14.1] |
| LightGBM (38 features) | 1.0139 | 0.2058 | +4.1 [+2.6, +5.4] |
| **Log-pool ensemble** | **1.0099** | **0.2049** | **−0.0 [−0.3, +0.3]**, a statistical tie |
| Pinnacle opening price | 1.0099 | 0.2049 | benchmark |
| Closing price + every model | 1.0073 | 0.2041 | −2.6 [−3.8, −1.4] |
| Pinnacle closing price | 1.0071 | 0.2041 | −2.8 [−3.8, −1.7] |

![Out-of-sample accuracy](reports/figures/model_skill.png)

| Betting signal (held-out 2019-25) | Bets | Beat the closing line | Mean CLV (95% CI) | Flat ROI (95% CI) |
|:---|---:|---:|:---|:---|
| Line shopping vs Pinnacle's fair price | 193 | **72.5%** | **+4.9%** [+3.0%, +6.7%] | +15.3% [−8.4%, +38.4%] |
| Log-pool ensemble | 261 | 65.9% | +3.0% [+1.5%, +4.5%] | +2.4% [−16.9%, +22.0%] |

![Backtest](reports/figures/equity_curve.png)

### What the study found

1. **No model built on results, shots and ratings beats the sharp market, and the ensemble learns
   that on its own.** The log-pool ensemble ties Pinnacle's opening price and puts a weight
   of about 1.1 on the market and about 0 on everything else. Results-and-shots data
   carries no information the opening line hasn't already priced.
2. **The original ensemble was broken, and the study caught it.** The M10 stacker scored
   *worse* than the market it was given as an input: a softmax over linear combinations
   of probabilities can't reproduce even one of its sources. Replacing it with
   **logarithmic opinion pooling**, which nests every source exactly, closed a 12×10⁻³
   log-loss gap ([ADR-0016](docs/adr/0016-log-opinion-pool-and-walk-forward-study.md)).
3. **The closing line can't be beaten on accuracy with results-and-ratings models, and this is tested
   directly rather than assumed.** Given Pinnacle's closing probabilities *plus*
   Dixon-Coles, Elo and LightGBM, the ensemble keeps a weight of about 1.1 on the closing
   line and about 0 on the models, and ties it in every split: Δ +0.16×10⁻³ overall,
   +0.02 in top flights, +0.29 in second divisions, with every 95% CI spanning zero.
   Results, shots and ratings are fully priced in by kickoff.
4. **Team news is the first signal that beats the opening line.** Odds move ~2.5
   percentage points between the pre-closing price and kickoff, and the models above
   predict none of that move. Adding API-Football's injury and suspension lists, and
   modelling the line move itself, beats Pinnacle's opening price on 4,608 held-out
   matches (2023-25, five top flights plus the Championship): Δ log loss −0.40×10⁻³,
   95% CI [−0.78, −0.05], closing about 14% of the gap to the close. The moves it predicts
   are still too small to bet profitably at Pinnacle's own price; weighting absences by
   player importance is next.
5. **The edge is in execution, not prediction.** Comparing six bookmakers' pre-closing
   prices against Pinnacle's de-vigged line beat Pinnacle's *closing* price on 73% of
   held-out bets, with mean closing-line value of +4.9% and a 95% CI well clear of
   zero. Closing-line value is the low-variance evidence of skill that professional
   bettors use. Profit itself is positive but, on a few hundred bets, not statistically
   significant, and the report says so. This independently reproduces the finding of
   Kaunitz, Zhong & Kreiner (2017), *[Beating the bookies with their own
   numbers](https://arxiv.org/abs/1710.02824)*, whose real-money version worked until
   bookmakers restricted their accounts.

**For scale:** industry estimates put long-term profitable sports bettors at roughly 3-5%
of all bettors. Consistently positive closing-line value is the standard signature of
that small group. This backtest shows it on held-out data, with the caveats in
[`reports/RESULTS.md`](reports/RESULTS.md) (soft books limit winners; a few hundred bets).

The honest framing matters here: a model claiming "70% accuracy" on football is either
predicting something trivial or leaking the future. This study reports proper scoring
rules against the hardest benchmark there is, with confidence intervals, a fixed
validation/test split and its caveats written down.

## Live

`make live` prices upcoming fixtures with everything known today, using only free data:

- **Prices and results:** football-data.co.uk's current-season results and `fixtures.csv`
  (upcoming matches with prices from ~10 bookmakers plus **Betfair Exchange**, refreshed
  several times a week). No key needed.
- **Team news:** the Fantasy Premier League API's live injury and suspension flags, with the
  time each story broke (Premier League). No key needed.
- **Real-time odds (optional):** a free [The Odds API](https://the-odds-api.com) key in `.env`
  as `SOCCER_QUANT_ODDS_API_KEY` overlays prices that are minutes old (about 25 refreshes a
  month on the free tier).

The board's fair price is Betfair Exchange's de-vigged price adjusted for team news, and it
flags bets where a bookmaker's price beats that fair price by more than 6% (odds ≤ 5), the
rule chosen on 2016-19 data. **Forward test** on 2025-26, a season no choice was tuned on,
scored against Betfair's closing price:

| | Bets | Mean CLV vs Betfair close (95% CI) | Beat the close |
|:---|---:|:---|---:|
| Line shopping vs Betfair, 2025-26 | 9 | +3.4% [−4.2%, +9.8%] | 78% |
| Line shopping vs Betfair, 2026-27 to date | 9 | +7.0% [+1.4%, +10.3%] | 78% |
| Model-driven value bets, 2025-26 | 42 | −3.3% [−6.2%, +0.0%] | 33% |

A GitHub Action (`.github/workflows/live-board.yml`) runs the board every Friday and
Tuesday on GitHub's free runners and archives each snapshot in
[`track-record/`](track-record/README.md): a public, timestamped record of every price
and value bet before kickoff, graded against results and Betfair's closing price in
[`track-record/SCORECARD.md`](track-record/SCORECARD.md).

Model-driven value bets lost to the close out of sample, so the live board does not use
them. Line shopping still beats the close, but opportunities against Betfair are rare
(about one a month across ten leagues), so the samples are small.

## How it works

```mermaid
flowchart LR
    subgraph Data
        A[football-data.co.uk<br/>ClubElo · Understat · FPL<br/>Open-Meteo · odds replay] --> B[Validation boundary<br/>bronze → silver]
        B --> C[(Point-in-time<br/>feature store)]
    end
    subgraph Models
        C --> D1[Elo]
        C --> D2[Dixon-Coles]
        C --> D3[Bayesian hierarchical<br/>Poisson · PyMC]
        C --> D4[LightGBM]
        D1 & D2 & D3 & D4 --> E[Ensemble<br/>log opinion pool]
    end
    subgraph Trading
        E --> F[Pricing<br/>Shin de-vig · EV · CLV]
        F --> G[Risk<br/>¼ Kelly · gate · VaR/CVaR]
        G --> H[Live paper-trading loop<br/>event bus]
        H --> I[Terminal dashboard]
    end
    E -. registry & experiment tracking .-> J[(Postgres)]
    H -. drift & freshness monitoring .-> K[Monitoring]
```

**Walk-forward protocol** (`soccer_quant.research`):

| Seasons | Role |
|:---|:---|
| 2012-13 | Burn-in: Elo warm-up, first Dixon-Coles window |
| 2013-15 | First out-of-sample base predictions; LightGBM training only |
| 2015-16 | First LightGBM out-of-sample season; ensemble fitting starts |
| 2016-19 | **Validation**: Dixon-Coles decay, bet thresholds, all choices |
| 2019-25 | **Test**: reported once, never used for a decision |

- **Dixon-Coles** is refit every week per country, on both divisions jointly over a
  two-year time-decayed window, so a newly promoted side has a real strength estimate on
  its first top-flight weekend.
- **Elo** carries ratings across seasons and divisions, handing promoted and relegated
  teams the ratings of the sides they replaced.
- **LightGBM** and the **ensemble** are refit before each season, only on seasons where
  their inputs were themselves out-of-sample.
- **Bets** use the best *pre-closing* price across six named books. Prices more than 25%
  above Pinnacle's are skipped as likely palpable errors. Bets are scored against
  Pinnacle's Shin-de-vigged *closing* probability, and staked with the platform's own
  25% Kelly policy.

## Engineering

- **1,600+ tests, strict mypy, ruff, black, pre-commit,** and CI/CD that builds and
  publishes a Docker image to GHCR. Statistical code is tested against closed forms,
  ground-truth recovery on synthetic data, and the scalar reference implementations it
  replaces.
- **Point-in-time correctness everywhere:** a feature "as of T" can only use facts known by
  T, enforced by the feature store's contract rather than by convention.
- **Performance where it matters:** vectorized likelihoods with exact analytic gradients
  made Dixon-Coles fits ~80× faster and ensemble fits ~40× faster, with the same
  optima. The full ten-league, thirteen-season study runs in about 4 minutes on a 2-core machine (after a one-time data download).
- **16 Architecture Decision Records** ([`docs/adr/`](docs/adr/README.md)) record why the
  system looks the way it does, including the costs accepted.
- NautilusTrader for execution and backtesting, confined behind a one-way integration
  boundary that CI enforces ([ADR-0002](docs/adr/0002-nautilus-integration-boundary.md)).

## Quickstart

Requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/). On macOS, LightGBM also needs
`brew install libomp`.

```bash
make install     # create the venv, install dependencies and git hooks
make research    # download the data, run the walk-forward study, regenerate reports/
make analytics   # load the study into DuckDB, run sql/, check it against the pandas code
make dashboard   # live paper-trading terminal dashboard over a replayed odds feed
make check       # lint, format check, strict type check, full test suite
```

Optional team-news data: put a free [API-Football](https://dashboard.api-football.com) key in
`.env` as `SOCCER_QUANT_API_FOOTBALL_KEY=...`, then run
`uv run python -m soccer_quant.research.team_news`. It downloads the injury lists (30
requests, inside the free plan's 100 a day), caches every response, and stops at the first
API error. `make research` picks the cache up automatically. The raw data is yours to use
under API-Football's terms and is never committed.

`make research` caches the season CSVs under `data/` and rewrites `reports/RESULTS.md`,
`reports/summary.json` and `reports/figures/` from scratch.

### SQL analytics

`make analytics` projects the cached study (`data/study.pkl`, built first if missing) and the
report's two bet sets into six normalised DuckDB tables (`leagues`, `matches`,
`odds_snapshots`, `pre_match_ratings`, `model_predictions`, `backtest_bets`) and runs the
queries in [`sql/`](sql/README.md): point-in-time 5- and 10-match team form, model-vs-market
spreads and closing-line value, and a strategy scorecard by league, season and Kelly stake
bucket. It then recomputes each result with the study's own pandas code and exits non-zero on
any disagreement. Add `--db data/analytics.duckdb` to keep the database for ad-hoc SQL, or
`--out reports/analytics` to write each query's result as CSV:

```bash
uv run python -m soccer_quant.analytics --db data/analytics.duckdb --out reports/analytics
```

The layer only reads the study; the models, `research.betting` and the staking policy are
unchanged.

## Repository layout

```
src/soccer_quant/
├── data/          providers, canonical schemas, validation, storage, point-in-time feature store
├── models/        elo_baseline, poisson, dixon_coles, bayesian, gbm, ensemble (+ log_pool)
├── pricing/       overround removal (proportional, Shin), expected value, CLV, settlement
├── risk/          staking policies, Monte Carlo bankroll simulation, risk metrics, risk gate
├── backtest/      signal-time backtest engine
├── research/      the walk-forward study, team-news line-move model, and report
├── analytics/     DuckDB loader and validator for the SQL in sql/
├── pipelines/     live pricing and the event-driven paper-trading loop
├── streaming/     event bus, live odds book, replay clock
├── terminal/      Textual dashboard
├── registry/      model registry  ·  experiment/  experiment tracking (Postgres)
├── monitoring/    data freshness and model drift
└── integrations/  NautilusTrader projection (the only package allowed to import it)
```

More: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) (system design, including a critical
review of its own weaknesses), [`docs/ROADMAP.md`](docs/ROADMAP.md) (milestone history) and
[`docs/FEATURE_STORE_XG_PIPELINE.md`](docs/FEATURE_STORE_XG_PIPELINE.md).

## Running the published image

CI builds the `Dockerfile`'s `prod` target on every push and publishes it to the GitHub
Container Registry on pushes to `main` and on `v*.*.*` tags:

```bash
docker build --target prod -t soccer_quant:prod .          # or build it yourself
docker pull ghcr.io/dhairyamittal8/soccer_quant:latest      # most recent main
docker run --rm ghcr.io/dhairyamittal8/soccer_quant:latest
```

If the package is private, authenticate first with a token that has `read:packages`:
`echo "$GHCR_TOKEN" | docker login ghcr.io -u <github-username> --password-stdin`.

## License

[MIT](LICENSE) © 2026 Dhairya Mittal

## Disclaimer

This is a research project. Nothing here is betting or financial advice, and historical
closing-line value does not guarantee future returns. Bookmakers routinely limit
accounts that beat them.

# soccer_quant

A quantitative research and pricing platform for soccer betting markets,
covering the Premier League, La Liga, Bundesliga, Serie A, Ligue 1, and the
UEFA club competitions (Champions League, Europa League, Conference
League).

This is a research-grade engineering platform, not a hobby betting script:
provider-agnostic data layer, fully typed Python, reproducible research,
and production-quality engineering throughout. See:

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — full system design and
  the rationale behind it, including a critical review of its own
  weaknesses.
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — the milestone-by-milestone
  implementation plan. Only one milestone is ever in progress at a time.
- [`docs/adr/`](docs/adr/README.md) — the decisions that shaped the system,
  the context that forced them, and the costs accepted.
- [`docs/FEATURE_STORE_XG_PIPELINE.md`](docs/FEATURE_STORE_XG_PIPELINE.md) —
  developer documentation for the xG feature pipeline (M7): data flow,
  point-in-time correctness, the feature catalog, and how to extend it.

## ArbForge (paper-trading arb / +EV research)

`src/soccer_quant/arbforge/` is a paper-only system on top of this
platform: The Odds API feed, arbitrage and +EV scanning, 0.25-Kelly sizing
capped at 5%, an append-only paper ledger with closing-line value, a
walk-forward backtest with a strict trust gate, and a local dashboard. It
never places bets. See [`docs/ARBFORGE.md`](docs/ARBFORGE.md) and
[`CLAUDE.md`](CLAUDE.md).

## Status

Milestones 1 through 13 are complete: project scaffolding and canonical
schemas (M1-M2); the first real data provider (football-data.co.uk) with
DuckDB+Parquet/PostgreSQL storage and bronze→silver ingestion (M3); the
point-in-time feature store, with its initial feature set — recent form,
rest days, home/away splits, and pre-match Elo ratings — built on top of
it (M4/M4.5); the Elo rating provider, the canonical `Prediction`
artifact, a Nautilus catalog projection, and a signal-time backtest engine
(M5); the first statistical prediction models — an independent Poisson
baseline and Dixon-Coles with time-decay weighting and the low-score
correlation correction, a shared score-line probability matrix covering
all four v1 markets, and calibration/evaluation against the bookmaker's
own implied probabilities and an Elo baseline (M6); the extended data
domains (M7) — Understat xG, Fantasy Premier League squad availability,
Open-Meteo matchday weather, referee officiating statistics, and pre-match
market odds, each with a provider adapter and a point-in-time-correct
feature set; and a Bayesian hierarchical Poisson model with partial
pooling of team attack/defence strength across teams, fit via PyMC's NUTS
sampler and validated against a fifth probability source through the same
backtest harness M6's models share (M8); and a LightGBM Match Winner
classifier (M9) — the first model to consume the Feature Store's
engineered output directly rather than raw match history, via a feature
engineering pipeline that joins every Feature Store definition
legitimately resolvable before kickoff into one row per fixture, trained
through LightGBM's core `Dataset`/`Booster` API and evaluated alongside
Poisson, Dixon-Coles, the bookmaker, and the Elo baseline through the
same unchanged M5 harness (M9); and a calibrated stacking ensemble over
the Elo baseline, Dixon-Coles, the Bayesian model, and LightGBM (M10) —
the platform's first model that combines other models' output rather
than raw match data, and "the model pricing actually consumes"
(ARCHITECTURE.md §6); and the pricing layer (M11) — implied probability
extraction and overround removal via both proportional and Shin's method,
expected value of a model's probability against a book's raw prices,
Closing Line Value tracking built directly on the M5 backtest engine's
signal-time-evaluated outcomes, and settlement for the three markets v1
actually prices (Match Winner, Over/Under 2.5, Both Teams To Score),
gated against the M2 taxonomy's own `MarketPhase`/`SettlementRule` so
Asian Handicap and Draw No Bet — real taxonomy members, but out of v1
scope — are rejected rather than guessed at; and the risk and staking
layer (M12) — staking policies behind one interface (full Kelly, 50%
Kelly, 25% Kelly by default, flat staking, and arbitrary custom ones),
Monte Carlo bankroll simulation and Risk of Ruin, the five portfolio risk
metrics (Sharpe, Sortino, maximum drawdown, VaR, CVaR), and the
independent risk gate over our own `Order`/`Position`/`RiskLimit` types;
and the model registry and experiment tracking layer (M13) — two
Postgres-backed interfaces (ADR-0011), one recording every training
attempt with the exact dataset version, config, and random seed behind
it, the other recording the subset promoted to a citable `model_version`,
plus the promotion path between them and the wrapper that records a run
around the existing fit/evaluation flow rather than duplicating it.

**That completes the research-and-sizing platform, and makes its output
reproducible**: a prediction can now be traced end to end from raw vendor
data through point-in-time features, a calibrated ensemble, a de-vigged
price and expected value, a proposed stake, and an independently-imposed
risk limit — and, since M13, from the `model_version` that prediction
carries back to the training run that produced it, its data snapshot, its
hyperparameters, and its seed. What remains on the roadmap (M14-M15) is
the rest of the operational layer — the live/paper trading loop and
production monitoring — not the quantitative core.

M13 deliberately stops short of artifact storage and of any "currently
serving" model concept: `artifact_uri` is an opaque pointer this layer
never opens, and `ModelRegistry.latest()` returns the most recently
registered entry for a family, explicitly not a promotion/rollback
mechanism. Both are M14's to decide against what a paper-trading loop
actually needs, rather than guessed at now (ARCHITECTURE.md §8.7 on
premature infrastructure).

The Bayesian model is the first in this platform to expose a full
posterior rather than a point estimate: `expected_goals` returns the
posterior-mean expected goals for a fixture, composing with
`scoreline_matrix`/`models.evaluation` exactly like the Poisson and
Dixon-Coles point estimates do, while `expected_goals_samples` exposes
every posterior draw for a posterior-based staking policy to consume
without refitting. M12's staking layer deliberately does not yet include
one: ADR-0004 rejects posterior sizing as the *default* in favour of a
25% Kelly fraction until live calibration data exists over a meaningful
sample, and `StakingPolicy` is a pluggable interface precisely so adding
it later is a new implementation rather than a redesign. Partial pooling —
shrinking a team's fitted strength toward the league mean in proportion to
how little its own data supports it — is what addresses the small-sample
problem an early-season flat model has no way to mitigate
(ARCHITECTURE.md §8.4).

LightGBM's `referee_form` gap is deliberate, not an oversight: that
feature set's join key (`referee_id`) is only known from the post-match
`RefereeMatchStats` record, and no provider in this system supplies a
pre-match referee assignment, so including it would resolve a training
row's join key from the very outcome a real pre-match prediction cannot
see yet.

The ensemble picks stacking over blending and Platt scaling over isotonic
regression — `ARCHITECTURE.md` §6 names both pairs as alternatives without
choosing. Isotonic regression is inherently one-dimensional and cannot
take four sources' probabilities as input directly; Platt scaling
generalizes naturally to a multi-source logistic combiner instead. Each
output category's logit is a linear combination of only the four sources'
own probability for that same category (a diagonal, not dense, combiner)
— the literal generalization of Platt's one-score-in-one-probability-out
shape to several scores of the same category. Fitting it needed a genuine
third, disjoint time window beyond the usual train/eval split every
earlier model's own evaluation test uses: the ensemble is itself a fitted
model, and its own held-out data must be fixtures none of its four inputs
were themselves trained on, or its fitted weights would overstate how
well the combination generalizes.

Every feature set is retrieved through the same point-in-time contract, so
a feature computed "as of `T`" may use only facts the system knew by `T`.
`market_odds` is the one set where knowledge time alone is not enough: a
season CSV lands in one ingest, so a fixture's pre-closing and closing
odds share an ingestion timestamp and must additionally be separated by
event time. Line movement and steam moves are deliberately *not*
modelled in `market_odds` — see M7 in the roadmap for why each is
unavailable when a pre-match model would need it. Closing Line Value was
the third thing `market_odds` deliberately left out, as a property of a
bet rather than of a fixture; it now lives in the pricing layer
(`pricing/clv.py`, M11), built directly on the M5 backtest engine's own
signal-time price selection.

Execution and backtesting will run on [NautilusTrader](https://nautilustrader.io),
consumed unmodified and confined behind a single integration package so the
rest of the platform stays engine-independent
([ADR-0002](docs/adr/0002-nautilus-integration-boundary.md)).

## Development setup

Requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/).

```bash
make install   # create the venv and install all dependencies (incl. dev)
make check     # lint, format-check, type-check, test — run before committing
```

See the `Makefile` for the full list of available targets, and
`.env.example` for the environment variables local development expects
(copy it to `.env` and fill in real values — `.env` is gitignored).

## Running the published image

`.github/workflows/ci-cd.yml` builds this repository's `Dockerfile`
`prod` target and publishes it to the GitHub Container Registry on every
push to `main` and on every `v*.*.*` tag (Milestone 15 commit 4;
`docs/ARCHITECTURE.md` §10). This repository is private, so the
published image is private too — pulling or running it requires
authenticating to GHCR first, the same as any other private package.

**Build it yourself** (no registry involved):

```bash
docker build --target prod -t soccer_quant:prod .
docker run --rm soccer_quant:prod   # smoke-tests the image; see Dockerfile's own CMD
```

**Authenticate to GHCR**, with a
[personal access token](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)
that has the `read:packages` scope (or, if you already use the `gh` CLI
and it was authorized with that scope, `gh auth token` in place of
`$GHCR_TOKEN` below):

```bash
echo "$GHCR_TOKEN" | docker login ghcr.io -u <your-github-username> --password-stdin
```

**Pull a specific, immutable build** by its commit SHA, or the latest
build off `main`, or a released version:

```bash
docker pull ghcr.io/dhairyamittal8/soccer_quant:sha-<full 40-character commit SHA>
docker pull ghcr.io/dhairyamittal8/soccer_quant:latest        # most recent main
docker pull ghcr.io/dhairyamittal8/soccer_quant:<X.Y.Z>       # a v X.Y.Z tag push
```

**Run it**:

```bash
docker run --rm ghcr.io/dhairyamittal8/soccer_quant:latest
```

## Repository layout

See `docs/ARCHITECTURE.md` §4 for the full annotated layout and the
reasoning behind it.

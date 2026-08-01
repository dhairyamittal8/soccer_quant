# soccer_quant — Engineering Design Document

Status: **Draft v1 — approved for Milestone 1 scaffolding**
Owner: rohil@ercindia.com
Last updated: 2026-08-01

## 1. Purpose and Scope

`soccer_quant` is a quantitative research and trading platform for association
football (soccer) betting markets, covering the Premier League, La Liga,
Bundesliga, Serie A, Ligue 1, and the three UEFA club competitions (Champions
League, Europa League, Conference League).

This document is not a feature wishlist. It is the engineering contract the
codebase must satisfy. Every module built in later milestones must be
traceable back to a section here, and any deviation from this design must be
recorded as an ADR (`docs/adr/`) explaining why.

The platform has two audiences, and the architecture must serve both without
compromising either:

1. **Research** — fitting and evaluating models (Dixon-Coles, Bayesian
   hierarchical, LightGBM, ensembles) against historical data, with full
   reproducibility.
2. **Production pricing** — turning live odds and current model state into
   priced edges and sized bets, on a schedule tight enough to act before
   lines move.

The single hardest constraint that shapes everything below is **point-in-time
correctness**: at both research time and live time, a model must only ever
see data that would genuinely have been available at the moment of
prediction. Getting this wrong is the most common and most fatal mistake in
quant sports betting systems — it silently inflates backtest performance and
the error is invisible until real capital is lost. This constraint drives
the data layer design more than any other requirement in the brief.

## 2. Non-Negotiable Principles

- **Provider-agnostic domain code.** No model, pricing, or risk code may
  import a vendor SDK or know a vendor's field names. All vendor detail is
  isolated behind adapters in `data/providers/`.
- **Point-in-time correctness by construction**, not by discipline. The data
  layer must make it structurally difficult to leak future information into
  a feature computed "as of" an earlier timestamp.
- **Immutable raw data.** Nothing we ingest is ever edited or deleted in
  place. Corrections arrive as new, separately timestamped records; history
  is reconstructable.
- **Reproducibility.** Given a dataset version, a config, and a random seed,
  any past model run must be exactly reproducible. Pinned dependencies,
  pinned data snapshots, and pinned seeds are mandatory, not aspirational.
- **Fully typed, tested, documented Python.** `mypy --strict` clean,
  docstrings on every public symbol explaining intent, tests for every
  module with non-trivial logic.
- **Incremental, milestone-gated delivery.** Nothing in a milestone is
  "mostly done." A milestone is complete when it is production-quality, or
  it is not started.

## 3. System Architecture

The system is a layered / hexagonal (ports-and-adapters) architecture. Inner
layers define interfaces; outer layers implement them. Dependencies point
inward only — `models/`, `pricing/`, and `risk/` never import a concrete
data provider or storage engine, only the `Protocol` interfaces defined in
`data/` and `core/`.

```
┌───────────────────────────────────────────────────────────────────┐
│  Pipelines / CLI  (application layer — orchestration entry points)  │
│  ingest · build-features · train · backtest · price-live · size-bet │
├───────────────────────────────────────────────────────────────────┤
│  Domain layer (pure, provider-agnostic, no I/O)                     │
│  ┌───────────────┐ ┌───────────────┐ ┌───────────────────────┐     │
│  │  models/       │ │  pricing/      │ │  risk/                 │     │
│  │  Elo, Poisson, │ │  implied prob, │ │  Kelly, Monte Carlo,   │     │
│  │  Dixon-Coles,  │ │  overround     │ │  drawdown, VaR/CVaR    │     │
│  │  Bayesian,     │ │  removal, EV,  │ │                        │     │
│  │  LightGBM,     │ │  CLV           │ │                        │     │
│  │  Ensemble      │ │                │ │                        │     │
│  └───────────────┘ └───────────────┘ └───────────────────────┘     │
├───────────────────────────────────────────────────────────────────┤
│  Data access layer (ports = Protocols; adapters = vendor code)      │
│  providers/ (adapters)  ·  schemas/ (canonical types)  ·             │
│  feature_store/ (point-in-time retrieval)  ·  registry/ (models)     │
├───────────────────────────────────────────────────────────────────┤
│  Storage layer                                                      │
│  Parquet (bronze/silver/gold, on local FS today, object-store-ready)│
│  DuckDB (embedded OLAP over Parquet)                                 │
│  PostgreSQL (metadata: registry, experiment runs, lineage, manifests)│
├───────────────────────────────────────────────────────────────────┤
│  Platform / cross-cutting                                            │
│  config/ · logging/ · core/ (exceptions, protocols, shared types)    │
└───────────────────────────────────────────────────────────────────┘
```

Rationale for hexagonal over a simpler layered app: the data vendor
landscape for football (odds, xG, injuries, weather) is fragmented, prone to
vendor churn, and expensive. Model and pricing logic must survive swapping
Understat for a paid xG feed, or Pinnacle's API for Betfair's, without
touching a single line of `models/` or `pricing/`. This is the same reason
trading firms isolate market-data feed handlers from strategy code.

## 4. Repository Layout

Monorepo, `src/`-layout Python package. A monorepo is the right call at
current team size (see ADR-0001): shared types (`core/`, `data/schemas/`)
are used by every layer, and a polyrepo would force premature versioning
overhead with no team big enough to need independent release cadences yet.

```
soccer_quant/
├── pyproject.toml
├── Makefile
├── Dockerfile
├── docker-compose.yml
├── .pre-commit-config.yaml
├── .env.example
├── README.md
├── docs/
│   ├── ARCHITECTURE.md          # this document
│   ├── ROADMAP.md
│   └── adr/                     # Architecture Decision Records
├── src/soccer_quant/
│   ├── core/                    # shared types, exceptions, Protocols — no I/O
│   ├── config/                  # layered configuration system
│   ├── logging/                 # structured logging setup
│   ├── data/
│   │   ├── schemas/             # canonical pydantic models (Match, Odds, ...)
│   │   ├── providers/           # vendor adapters implementing core Protocols
│   │   ├── ingestion/           # bronze -> silver pipelines
│   │   ├── storage/             # Parquet/DuckDB/Postgres repositories
│   │   └── feature_store/       # point-in-time feature retrieval + registry
│   ├── models/
│   │   ├── elo/
│   │   ├── poisson/
│   │   ├── dixon_coles/
│   │   ├── bayesian/
│   │   ├── gbm/
│   │   └── ensemble/
│   ├── pricing/
│   ├── risk/
│   ├── backtest/
│   ├── registry/                # model registry (artifacts + metadata)
│   ├── experiment/               # experiment tracking integration
│   └── pipelines/               # CLI entry points wiring layers together
├── tests/
│   ├── unit/                    # mirrors src/soccer_quant structure
│   ├── integration/             # pipeline-level, uses fixture data
│   └── fixtures/
├── configs/                     # YAML config per environment
└── scripts/
```

`notebooks/` is deliberately excluded from the initial layout. Research
exploration is legitimate, but notebook code must never be the source of
truth for a production path — anything that matters gets promoted into
`src/soccer_quant/` with tests. We will add `notebooks/` in the milestone
where exploratory research actually starts, not before, to avoid an empty
directory inviting untested throwaway code into the repo early.

## 5. Data Layer

### 5.1 Domains covered

Match results, odds (pre-match and live) and odds movement, xG, player
statistics, team statistics, Elo ratings, injuries, suspensions, transfers,
weather, referee statistics, rest days, fixture congestion, team news, and
market sentiment where feasible.

### 5.2 Provider-agnostic ports

For each data domain, `core/protocols.py` (or a per-domain module) defines a
`Protocol` describing what the domain layer needs, independent of any
vendor's API shape, e.g. conceptually:

- `MatchResultsProvider` — historical/fixture results for a competition.
- `OddsProvider` — pre-match and live odds snapshots, per bookmaker.
- `XgProvider`, `InjuryProvider`, `WeatherProvider`, `RefereeStatsProvider`,
  `TransferProvider`, `SentimentProvider` — one per domain.

Concrete vendor adapters live in `data/providers/<vendor>/` and implement
these Protocols, translating vendor-specific payloads into the canonical
schemas below. **We will implement one concrete adapter per domain only when
that domain's milestone arrives** — defining all Protocols now (cheap,
stable) while deferring adapter implementation (expensive, vendor-specific,
prone to churn) avoids speculative work against APIs we haven't evaluated
yet. See §8.2.

### 5.3 Canonical schemas

Every entity — `Match`, `Team`, `Player`, `OddsQuote`, `XgRecord`,
`InjuryReport`, `WeatherObservation`, `RefereeRecord`, `TransferRecord` — has
exactly one canonical `pydantic` definition in `data/schemas/`. Vendor
payloads are validated and mapped into these at the adapter boundary; no
vendor-shaped dict ever crosses into `ingestion/`, `models/`, or beyond.
Invalid data is rejected at the boundary, not silently coerced.

### 5.4 Bitemporal modeling and point-in-time correctness

Every fact carries two timestamps:

- `event_time` — when the fact became true in the world (kickoff time, when
  an injury actually occurred, when an odds quote was live).
- `ingested_at` — when our system learned the fact.

`ingested_at` is always the field used to answer "what did we know, and
when." A feature computed "as of" time `T` for a match may only use records
with `ingested_at <= T`, regardless of `event_time`. This applies even to
data that looks static in hindsight — e.g., an injury report is not
knowable before it was published, so a naive join on `event_time` alone
would leak information a live system never had.

This is enforced structurally by the feature store's retrieval API (§5.6),
not left to each model author to remember.

### 5.5 Storage: medallion architecture

- **Bronze (raw)** — exact vendor payloads as received, append-only,
  Parquet, partitioned by `provider/domain/date`. Never mutated. This is
  our audit trail and lets us re-derive silver/gold if a transformation bug
  is found, without re-fetching from vendors.
- **Silver (curated)** — canonical-schema, deduplicated, validated records.
  One table per entity, partitioned by competition/season.
- **Gold (feature-ready)** — point-in-time joined, model-ready feature
  tables, produced only by the feature store's build pipeline.

Parquet is the file format across all three zones: columnar, portable,
cheaply compressible, and queryable directly by DuckDB without a server
process — appropriate for a single-team research platform where running a
Spark/Hive-style cluster would be pure overhead.

DuckDB is the embedded OLAP engine used for all analytical queries over
Parquet (feature computation, backtesting joins, ad hoc research). It is
chosen over a hosted warehouse because it runs in-process, has no
infrastructure to operate, and is fast enough at the data volumes a
handful of leagues over a decade of history produce (low tens of millions
of rows, not billions).

PostgreSQL holds only transactional/relational metadata that benefits from
ACID guarantees and foreign keys: the model registry, experiment run
records, dataset version manifests, and pipeline run/lineage logs. It never
holds match-level or odds-level data volumes — that stays in Parquet.

Object storage access goes through a small storage interface
(`data/storage/`) so that today's local filesystem backend can be swapped
for S3/GCS later without touching callers. We do not build the cloud
backend now — YAGNI — but we do not hardcode local paths through business
logic either.

### 5.6 Feature store

The feature store is the only place permitted to join across entities to
produce model inputs. Its retrieval contract is conceptually
`get_features(entity_ids, as_of: datetime) -> FeatureFrame`, and it is the
sole enforcement point for the bitemporal rule in §5.4. Feature
*definitions* are named, versioned, and registered (which raw tables they
read, which transformation code version produced them), so a model trained
on `features_v3` can always be reproduced even after `features_v4` ships.

## 6. Model Layer

All models implement a common interface: `fit(training_data) -> FittedModel`
and `predict_proba(fixtures) -> MatchProbabilities`, where
`MatchProbabilities` expresses at minimum home/draw/away probabilities and,
where the model supports it, a full scoreline or goal-count distribution
(needed by pricing for Asian handicap / over-under markets later).

- **Elo** — dynamic team strength with home-advantage and margin-of-victory
  adjustment. Cheap, robust baseline; also a useful input feature to the
  GBM model.
- **Poisson** — independent home/away goal-scoring-rate model
  (attack/defense strength ratings). Simple, interpretable, a sanity-check
  baseline for Dixon-Coles.
- **Dixon-Coles** — bivariate Poisson with the low-score correlation
  adjustment (ρ) and exponential time-decay weighting of historical
  matches. The standard academic baseline for football match modeling;
  must be validated against published reference parameter estimates on a
  public dataset, not just "it runs" (see §8.5).
- **Bayesian Hierarchical Poisson** — partial pooling of team
  attack/defense strengths across teams and leagues, fit via MCMC (PyMC).
  This directly addresses the small-sample problem in §8.4: early-season
  team ratings are unreliable under a flat model, and hierarchical pooling
  shrinks them toward league-level priors. It also produces a full
  posterior, giving calibrated uncertainty that fractional Kelly sizing
  needs (§7).
- **LightGBM** — gradient-boosted trees over engineered features (form,
  rest days, injuries, referee tendencies, etc.), capturing nonlinear
  interactions the parametric models can't.
- **Ensemble** — combines the above via calibrated stacking/blending
  (isotonic regression or Platt scaling on held-out data). This is the
  model pricing actually consumes; individual models are diagnostic and
  ensembling inputs.

Every model is evaluated primarily on **calibration** (Brier score, log
loss, reliability diagrams), not accuracy — a well-calibrated model that
says "42% chance" and is right 42% of the time is worth more to a pricing
system than a model that predicts the winner more often but is
overconfident.

## 7. Pricing and Risk

**Pricing** turns odds into decision inputs: implied probability
extraction, overround/vig removal (proportional method, and Shin's method
as the more theoretically defensible option for markets with informed
money), expected value versus the model's probability, and Closing Line
Value tracking. CLV — not short-run P&L — is the primary metric of whether
the system has genuine edge, because P&L variance over any realistic sample
size is dominated by variance, not skill.

**Risk** sizes and bounds exposure: Kelly Criterion and fractional Kelly
(quarter/half-Kelly, standard practice because Kelly sizing is sensitive to
probability-estimation error, and our model probabilities are estimates,
not truths — sizing must account for that uncertainty, not just the point
estimate), Monte Carlo bankroll simulation, risk of ruin, and portfolio-level
Sharpe, Sortino, maximum drawdown, VaR, and CVaR.

## 8. Critical Review — Weaknesses and Mitigations

An honest system design names its own risks before someone else finds them.

### 8.1 Point-in-time correctness is the single biggest risk

Discussed in §5.4. Mitigation: it is enforced in the feature store's API
surface, and every backtest run asserts no feature was built from data with
`ingested_at` after the prediction's `as_of` time — a violation fails the
run, it does not warn.

### 8.2 Over-engineering the data layer against vendors we haven't chosen

Defining Protocols for seven data domains today, before evaluating a single
real vendor, risks designing interfaces that don't fit real payloads.
Mitigation: Protocols are cheap and revisable; we commit to implementing
only one concrete adapter per domain, in the milestone where that domain is
actually needed, and we expect to revise a Protocol the first time a real
adapter is built against it. The Protocol is a hypothesis until a real
adapter validates it, not a contract carved in stone on day one.

### 8.3 Odds data is a logistics and legal dependency, not just an engineering one

Live and historical odds — especially from sharp books like Pinnacle or an
exchange like Betfair — typically require paid API access or fall into
ToS-ambiguous scraping territory. This is a vendor/legal decision, not
something the architecture can solve. Mitigation: the `OddsProvider`
Protocol is designed vendor-agnostically specifically so this decision can
be made and changed later without a rewrite; the roadmap does not assume a
specific odds vendor until the milestone that requires picking one.

### 8.4 Small sample sizes per team-season

A single Premier League season is 38 matches per team; early-season
ratings under any model are high-variance. Mitigation: Dixon-Coles uses
time-decay weighting across seasons, and the Bayesian hierarchical model
explicitly pools across teams/leagues to shrink noisy early estimates — this
is why that model is in scope rather than optional.

### 8.5 Statistical model correctness is hard to unit-test naively

"It runs and returns a number" is not evidence a Poisson or Dixon-Coles
implementation is correct. Mitigation: models are validated against
published reference parameter estimates on a public dataset (e.g., the
original Dixon & Coles 1997 paper's fitted values, or a well-known open
football dataset) as part of their test suite, in addition to unit tests
of individual functions.

### 8.6 Backtests must simulate realistic execution, not just closing odds

A naive backtest that checks model probability against closing odds
overstates achievable edge — real execution faces price movement between
signal and bet placement, and limited liquidity at a given price.
Mitigation: the backtest engine (its own milestone) models bets against the
odds available at signal time, tracks CLV to closing as a diagnostic, and
does not assume closing-line prices were achievable.

### 8.7 Model registry / experiment tracking must not become premature infrastructure

Standing up MLflow (or similar) before there is a single model to track is
pure overhead. Mitigation: `registry/` and `experiment/` define the
interfaces early (so model-training code is written against a stable API)
but the concrete backend is deferred to the milestone where the first real
model is trained; a lightweight Postgres-backed implementation is
acceptable before reaching for heavier infrastructure.

### 8.8 Reproducibility requires more than "we used git"

Mitigation: dependency versions are locked (not just pinned ranges), data
snapshots are versioned and immutable once referenced by a training run,
and every model artifact records its exact data version, config, and
random seed. A model run that cannot be exactly reproduced from its
registry entry is treated as a bug.

### 8.9 Monorepo is a decision, not a default

Recorded as ADR-0001. Revisit if/when the team grows enough that
independent deploy cadences for, say, the pricing pipeline versus the
research library outweigh the cost of coordinating a split.

## 9. Testing Strategy

- **Unit tests** for every module with non-trivial logic, mirroring
  `src/soccer_quant/` structure under `tests/unit/`.
- **Integration tests** exercising full pipelines (ingest → feature store →
  model → pricing) against fixture data in `tests/fixtures/`, not live
  vendor calls.
- **Statistical correctness tests** for models, validated against published
  reference values (§8.5), not merely "does not raise."
- **Property-based tests** (hypothesis) for numerically sensitive code —
  probability outputs must sum to 1, Kelly stakes must never exceed
  bankroll, etc.
- **No-lookahead assertions** built into the backtest and feature store
  test suites specifically, since this is the failure mode with the
  highest cost if missed (§8.1).

## 10. Engineering Platform

- **Configuration** — `pydantic-settings`, layered: code defaults → YAML
  per environment (`configs/`) → environment variables → explicit CLI
  overrides. Secrets are never committed; they come from environment
  variables or a secrets manager, never from `configs/*.yaml`.
- **Logging** — structured (JSON) via `structlog`, with a run/correlation
  ID threaded through every pipeline invocation so a single training or
  pricing run's logs can be reconstructed end to end.
- **CI/CD** — GitHub Actions: ruff (lint), black (format check), mypy
  (strict type check), pytest (with coverage), Docker image build, on
  every push and merge to main.
- **Docker** — multi-stage build (separate dev/prod images), docker-compose
  for local Postgres alongside the app during development.
- **Monitoring** — deferred beyond structured logging until there is a live
  pipeline to monitor (§8.7 reasoning applies equally here); the interface
  for emitting metrics is kept generic so Prometheus or similar can be
  added later without refactoring call sites.

## 11. Decision Log

See `docs/adr/` for individual Architecture Decision Records. Any deviation
from this document during implementation must be captured as a new ADR
before the code merges, not after.

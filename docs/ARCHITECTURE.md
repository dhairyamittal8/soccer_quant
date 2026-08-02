# soccer_quant — Engineering Design Document

Status: **v2 — architecture decisions locked, approved through Milestone 2**
Owner: rohil@ercindia.com
Last updated: 2026-08-02

Changes in v2: the six open architectural decisions are resolved and recorded
as ADR-0002 through ADR-0007 (execution/backtesting engine, market scope,
staking policy, storage split, secrets, canonical dataset ownership). The
pre-Milestone-2 consistency review then found this document's provider-port
and canonical-entity specifications conflicted with `DATA_LAYER_DESIGN.md`;
ADR-0008 resolves the former and §5.2/§5.3 are rewritten to match the latter.

Sections §3.1, §5.3.1, §5.7, §6.1, §7.1, and §8.10 are new; §5.2, §5.3, §5.4,
§5.5, §10, and §11 are revised. The ADRs are binding where this document
summarises them.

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
- **Engine-independent domain code.** The execution and backtesting engine
  (NautilusTrader, ADR-0002) is infrastructure we depend on, never a
  dependency of our domain logic. Every package except
  `integrations/nautilus/` must import, test, and run with `nautilus_trader`
  absent from the environment. See §3.1.
- **We own the canonical data model.** Gold is defined by our schemas and
  stored independently of any engine; engine-specific datasets are derived
  projections rebuilt from Gold, never sources of truth (ADR-0007, §5.7).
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
│  Integrations (outermost — the only layer aware of third-party engines)│
│  integrations/nautilus/  (execution + backtest engine adapter, §3.1)  │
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

### 3.1 Execution and backtesting: the engine integration boundary

Order management, fill reconciliation, portfolio accounting, and event-driven
simulation are solved problems with expensive, subtle failure modes and no
edge in them. We use **NautilusTrader** for all of it, plus its official
Betfair adapter (ADR-0002). We do not build an OMS.

What that buys, and the constraint it comes with, are inseparable. The
constraint is that the dependency runs strictly one way:

```
domain (pure)  ←  integrations/nautilus/  →  nautilus_trader (unmodified)
```

Four rules make this real rather than aspirational:

1. **Nautilus is consumed unmodified.** No fork, no patch, no edit to the
   vendored tree. A patched execution engine cannot be upgraded, and an
   unupgradeable execution engine is a liability. Anything we need differently
   is solved on our side of the boundary or upstreamed.
2. **`integrations/nautilus/` is the only package permitted to import
   `nautilus_trader`.** Everything else — `core/`, `data/`, `models/`,
   `pricing/`, `risk/`, `backtest/`, `pipelines/` — must be importable and
   testable with Nautilus absent entirely.
3. **The betting logic is ours; the engine is plumbing.** Prediction, pricing,
   staking, and risk *rules* are pure code over our canonical types. Nautilus
   provides the event loop, order lifecycle, portfolio state, and venue
   connectivity around them. In particular, our risk rules are **not** a
   Nautilus `RiskEngine` subclass: they are pure objects over our own
   `Order`/`Position`/`RiskLimit` types, which the integration layer wires
   into the engine's risk path. The rule is enforced inside the engine's
   non-bypassable event path without the rule itself knowing the engine
   exists.
4. **The boundary is machine-enforced.** An import-lint rule fails CI on any
   `nautilus_trader` import outside `integrations/nautilus/`. It lands with
   the integration package, not before there is anything to guard.

The payoff is sim/live parity — the same strategy code path runs in backtest
and live, differing only in which execution client is wired in — without
paying for it in portability. If Nautilus is ever outgrown, the blast radius
is one package; models, pricing, staking, risk rules, schemas, and the entire
data layer are untouched.

The cost, accepted openly: a translation layer between our canonical types and
Nautilus's `Data`/`Instrument`/`Order` types has to be written and maintained,
and where reaching a Nautilus feature through the boundary is awkward, the
resolution is to widen the adapter — never to leak Nautilus types inward.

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
│   │   ├── validation/          # boundary validation + quarantine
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
│   ├── integrations/
│   │   └── nautilus/            # ONLY package that may import nautilus_trader (§3.1)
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

**One** `Protocol` describes what a data provider is, parameterised by which
dataset is being asked for (ADR-0008). Not one Protocol per domain: real
providers are multi-domain (football-data.co.uk serves fixtures *and* odds;
FBref serves team *and* player statistics), and rate-limit, cache, and
update-pattern policy varies per dataset *within* a provider, so the natural
unit is `(provider, dataset)`, not `domain`.

```
DataProvider:
    provider_id, tier, supported_datasets, compliance_flag
    rate_limit_policy(dataset) / cache_policy(dataset) / update_pattern(dataset)
    fetch_raw(dataset, params) -> RawBatch      # exactly what the vendor returned
    parse(raw) -> list[CandidateRecord]         # canonical *shape*, not yet validated
```

`parse` returns candidates, not validated records. An adapter constructing
canonical models directly would raise on the first malformed row and have no
way to report it — the row would either abort the batch or be swallowed by a
`try` inside the adapter, and both outcomes lose the signal that a provider is
drifting. Emitting candidates lets the validation layer (§5.3.1) accept what is
valid and quarantine the rest *with a reason*. Translation is
provider-specific; validation is not, and they are kept apart accordingly.

`fetch_raw` and `parse` are the only two methods a new adapter writes.
Retry, rate limiting, caching, and ingestion logging are applied *around* the
adapter by composition, so vendor quirks can never leak into shared
infrastructure. The domains in §5.1 appear as `DatasetType` members, not as
separate interfaces — which is the correct level, since no domain-layer code
ever calls a provider: models, pricing, and risk read Gold and the feature
store, and only ingestion talks to providers at all.

Concrete vendor adapters live in `data/providers/<vendor>/`. **We implement
one concrete adapter per domain only when that domain's milestone arrives** —
defining the port now (cheap, stable) while deferring adapters (expensive,
vendor-specific, prone to churn) avoids speculative work against APIs we
haven't evaluated yet. See §8.2. The full field-level specification is
`DATA_LAYER_DESIGN.md` §3.

### 5.3 Canonical schemas

Every entity has exactly one canonical `pydantic` definition in
`data/schemas/`. The entity set is specified field-by-field in
`DATA_LAYER_DESIGN.md` §2.1, which is authoritative; in summary:

`Competition`, `Season`, `Team`, `Player`, `Venue`, `Fixture`, `MatchResult`,
`MatchTeamStats` (carries xG), `PlayerMatchStats`, `TeamRating`,
`MarketValue`, `TransferEvent`, `OddsQuote`, `WeatherObservation`.

Injury, suspension, referee-statistic, and team-news entities join this list
in M7 with the adapters that populate them — the domains are in scope (§5.1),
but their canonical shape should be settled against a real provider payload
rather than guessed at now.

Every record carries the shared provenance envelope (`canonical_id`,
`record_version`, `ingested_at`, `sources[]`, `as_of`), with `canonical_id` a
deterministic hash of the entity's natural key rather than a random UUID — so
re-ingesting the same raw data is idempotent without a lookup round-trip.

Vendor payloads are validated and mapped into these at the adapter boundary;
no vendor-shaped dict ever crosses into `ingestion/`, `models/`, or beyond.
Invalid data is rejected at the boundary, not silently coerced — it goes to
quarantine with a reason code (§5.3.1), rather than being dropped.

#### 5.3.1 Rejected data is quarantined, not discarded

A record failing validation is written to a quarantine store with the reason
it failed and the raw payload that produced it. Silently dropping bad records
makes a provider's schema drift invisible: the pipeline keeps succeeding, row
counts sag, and nobody notices until a model is trained on a quietly truncated
dataset. Quarantine turns that into a countable, alertable quantity.

### 5.4 Bitemporal modeling and point-in-time correctness

Every fact carries two timestamps:

- `event_time` — when the fact became true in the world. This is a *role*, not
  a universal field name: the entity-specific field filling it is
  `Fixture.kickoff_utc`, `OddsQuote.observed_at`, `TeamRating.as_of`, and so
  on. The canonical base model exposes it uniformly so point-in-time logic
  never needs to know which entity it is looking at.
- `ingested_at` — when our system learned the fact. Universal, on the
  envelope.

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
ACID guarantees and foreign keys: the crosswalk, the model registry,
experiment run records, dataset version manifests, configuration audit,
pipeline run/lineage logs, and — once they exist — the capital-affecting
operational records (orders, fills, positions, the bankroll ledger, risk
limits and breaches). It never holds match-level or odds-level data volumes
— that stays in Parquet. Where Postgres and Parquet could ever disagree about
anything money-related, **Postgres is the system of record.**

**SQLite is not used anywhere in this system** (ADR-0005) — not in production,
not as a lighter local substitute for Postgres, and not as a test double for
it. The substitution is tempting and the trade is bad: it creates two schema
dialects, guarantees the one exercised daily in development is not the one
that runs in production, and puts that divergence in the component whose bugs
cost money directly. `docker-compose` already provides a real Postgres
locally. Repository interfaces are tested against in-memory fakes; the
Postgres-backed implementations are tested against a real Postgres.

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

### 5.7 Gold is canonical; engine datasets are derived projections

Gold is defined by our canonical schemas, stored under our own medallion
layout, versioned by our own dataset registry, and queried with DuckDB. It is
provider-agnostic *and* engine-agnostic (ADR-0007).

The backtesting engine consumes its own data types, and there is a shortcut
available: emit Nautilus types from ingestion directly and treat its catalog
as the dataset. We decline it. That would make a third-party trading framework
the definition of what a football match *is* in this system, force every
non-backtest consumer — training, calibration analysis, ad hoc research,
reporting — to import a trading framework to read a fixture, and turn a future
engine change from an adapter rewrite into a data migration.

Instead, `integrations/nautilus/` builds a Nautilus-readable dataset *from*
Gold on demand. It is a build artifact: reproducible, rebuildable, and never
read by anything other than the engine.

```
providers → bronze → silver → crosswalk → GOLD (canonical, versioned)
                                            │
                          ┌─────────────────┼──────────────────┐
                          ▼                 ▼                  ▼
                   feature store      research / DuckDB   integrations/nautilus
                    (training)         (ad hoc analysis)   → engine catalog
                                                             (derived, rebuildable)
```

Every arrow points away from Gold; none point back into it. No canonical
schema in `data/schemas/` may be defined in terms of, or constrained by, an
engine type.

The projection can drift from Gold, and that is a correctness risk, not a
performance one. Mitigation: the projection records the exact
`dataset_version` it was built from, and a backtest requesting a version the
projection was not built from **rebuilds it** rather than silently running
against whatever is on disk.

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

### 6.1 Market scope and what it demands of the model layer

Markets are implemented in this order (ADR-0003):

| # | Market | Phase | Requires from the model layer |
|---|---|---|---|
| 1 | Match Winner (1X2) | v1 | Outcome probabilities over {home, draw, away} |
| 2 | Over/Under 2.5 goals | v1 | Total-goals distribution |
| 3 | Both Teams To Score | v1 | Joint scoreline distribution (or an explicit dependence assumption) |
| 4 | Asian Handicap | Later | Joint scoreline distribution + margin handling, incl. quarter lines |
| 5 | Draw No Bet | Later | 1X2 probabilities + void-on-draw settlement |
| 6 | Correct Score | Future | Full scoreline distribution with usable tail accuracy |

Over/Under is scoped to the **2.5 line** for v1 — the schema carries the line
as data from the start, but modelling and pricing target 2.5 only, since it is
by far the most liquid total and further lines are a coverage change once a
total-goals distribution exists.

Two consequences bind earlier milestones than the pricing work itself:

- Everything past market 1 needs a **goals** model, not a **result** model.
  This is why `predict_proba` must eventually expose a scoreline/goal-count
  distribution rather than three numbers — markets 2–6 make that mandatory
  rather than optional.
- The canonical market taxonomy must express all six **now** (Milestone 2),
  including settlement semantics that are not win/lose: Draw No Bet voids on a
  draw, whole-number Asian Handicaps push, and quarter-line Asian Handicaps
  can half-win or half-lose. Retrofitting these after odds history has been
  ingested against a narrower taxonomy would mean reprocessing that history.
  Milestone 2 defines the vocabulary; the code that *acts* on it arrives with
  the pricing layer.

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

### 7.1 Staking policy

**The default is fractional Kelly at 25%** (ADR-0004). Kelly is
growth-optimal given the *true* probability; we have an estimate, and the
penalty is asymmetric — overestimating edge destroys capital far faster than
underestimating it forgoes growth. A quarter fraction is the standard, robust
correction for that estimation error.

Supported policies, behind one interface: full Kelly, 50% Kelly, 25% Kelly
(default), flat staking, and arbitrary custom policies. Full Kelly is kept as
the analytic reference every fraction is defined against and as a backtest
upper bound, not as an operating point. Flat staking is the honest baseline:
any Kelly variant that cannot beat it in backtest is not earning its
complexity.

Three properties are structural, not conventions:

- **The Kelly fraction is configuration, not code.** Tuning it must never
  require a redeploy, and the resolved value is recorded on every run so any
  historical stake is reproducible.
- **Staking proposes; risk disposes.** A policy returns a *proposed* stake;
  the risk layer independently caps or vetoes it. No policy — including a
  custom one — can size past a risk limit.
- **A staking policy is a pure function** of (edge, odds, bankroll state,
  parameters). No I/O, no engine dependency, no venue awareness. That is what
  makes it exhaustively property-testable, which is the only practical way to
  gain confidence in code whose bugs are silent and compounding.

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

### 8.10 Depending on a third-party engine imports its assumptions

Adopting NautilusTrader (§3.1) removes a large, dangerous body of work. It
also inherits a data model designed for financial exchanges, and betting
markets are not a natural fit for it: a fixture-market-selection is not
obviously an "instrument," and a betting exchange's back/lay mechanics differ
from an order book's.

This is the real risk in ADR-0002, and it is deliberately **not** solved in
advance. Designing the instrument mapping now, against a data layer that does
not exist and odds data we have not yet ingested, would be speculation
hardened into code. It is an explicit open design problem for the integration
milestone.

Mitigations, in order of importance:

- The integration boundary means the mapping problem is confined to one
  package. If it turns out badly, it is rewritten in place, and nothing
  upstream of it changes.
- Nothing else in the platform waits on it. The data layer, models, pricing,
  and staking are all engine-agnostic by construction and can be built and
  validated before the mapping is settled.
- Because Gold is canonical (§5.7), a failed mapping never corrupts our data
  — the projection is rebuildable, so a bad mapping is a bug, not data loss.

The residual risk we are accepting: if Nautilus's instrument model proves
genuinely incapable of expressing exchange betting markets, we lose the
integration work and revisit ADR-0002. We do not lose the models, the data
layer, or the schemas.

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
- **Secrets** — local development uses environment variables loaded from a
  gitignored `.env`, typed `SecretStr` so a credential cannot leak into a
  repr, traceback, or log line. All credential access goes through a
  `SecretsProvider` interface (ADR-0006) whose only implementation today is
  the environment-variable one; Vault or a cloud secrets manager is added
  later as another implementation, with no change at any call site. Three
  rules bind every implementation: config references a secret **by name,
  never by value** (the resolved config is recorded with every run, so a
  secret in config is a secret in permanent storage); ingestion credentials
  and trading credentials are separate credential sets; and paper and live
  exchange credentials are **different accounts entirely**, never one
  credential selected by a config flag — a config bug must not be able to
  turn a paper run live, which is prevented by the live credential being
  *absent* from a paper environment rather than conditionally unused.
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

| ADR | Decision | Sections |
|---|---|---|
| [0001](adr/0001-monorepo.md) | Monorepo over polyrepo | §4, §8.9 |
| [0002](adr/0002-nautilus-integration-boundary.md) | NautilusTrader as execution/backtesting engine, behind a one-way integration boundary | §2, §3.1, §8.10 |
| [0003](adr/0003-initial-market-scope.md) | Initial market scope and ordering | §6.1 |
| [0004](adr/0004-staking-policy.md) | Fractional Kelly (25%) as the default staking policy | §7.1 |
| [0005](adr/0005-storage-split.md) | DuckDB + Parquet for analytics, PostgreSQL for metadata, no SQLite | §5.5 |
| [0006](adr/0006-secrets-interface.md) | Pluggable secrets interface, env vars for local development | §10 |
| [0007](adr/0007-gold-is-canonical.md) | Gold is canonical; engine datasets are derived projections | §2, §5.7 |
| [0008](adr/0008-single-dataset-parameterised-provider-port.md) | One dataset-parameterised provider port, not one Protocol per domain | §5.2 |

The ADRs are binding where this document summarises them; where the two
disagree, the ADR is the record of what was actually decided and this document
is the summary that needs fixing.

Any deviation from this document discovered during implementation must be
captured as a new ADR before the code merges, not after. ADRs are immutable
once accepted — a decision that turns out to be wrong is superseded by a new
ADR, never edited in place, so the reasoning that looked right at the time
stays legible later.

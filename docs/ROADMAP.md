# soccer_quant — Implementation Roadmap

Status: Draft v1 — Milestone 1 in progress
Companion document: `docs/ARCHITECTURE.md`

## Rules governing every milestone

1. A milestone is not "started" until this document lists it as in
   progress, and not "done" until it is production-quality: typed, tested,
   documented, and free of placeholder code.
2. No milestone may implement functionality scoped to a later milestone,
   even if convenient in the moment (e.g., no betting models before M6+, no
   real vendor calls before their designated milestone).
3. Each milestone should correspond to one or a small number of focused,
   reviewable commits — not one giant commit.
4. Any deviation from `ARCHITECTURE.md` discovered while implementing a
   milestone is recorded as an ADR before the code merges.

## Milestones

### M1 — Project Scaffolding & Engineering Foundations *(current)*

Repository structure, `pyproject.toml` with locked dependencies, Ruff,
Black, MyPy (strict), pytest, pre-commit, Docker + docker-compose,
Makefile, structured logging setup, layered configuration system,
`.env` management, and the empty-but-typed package skeleton matching
`ARCHITECTURE.md` §4. No data, no models, no I/O logic — only the
scaffolding everything else will be built on.

### M2 — Core Domain Types & Canonical Schemas

`core/` shared types, exceptions, and Protocols (`MatchResultsProvider`,
`OddsProvider`, etc. per ARCHITECTURE.md §5.2). Canonical `pydantic`
schemas for every entity in §5.3. Storage-layer repository abstractions
(Parquet/DuckDB/Postgres) implemented and tested against fixture data —
no real vendor integration yet.

### M3 — First Real Data Provider & Bronze→Silver Ingestion

Evaluate and select one historical-results provider and one odds
provider. Implement their adapters against the M2 Protocols. Build the
bronze (raw, immutable) and silver (curated, validated) ingestion
pipeline for one competition (Premier League) as the proving ground.

### M4 — Feature Store (Point-in-Time Correct)

Feature definition registry and the `get_features(entity_ids, as_of)`
retrieval API from ARCHITECTURE.md §5.6, including the no-lookahead
enforcement and its dedicated test suite. Initial feature set: recent
form, rest days, home/away splits — enough to support the Elo and
Poisson baselines.

### M5 — Elo Baseline + Backtest Engine v1

Elo model implementation. First version of the backtest engine,
including realistic execution modeling (signal-time odds, not closing
odds — ARCHITECTURE.md §8.6) and evaluation metrics (Brier score, log
loss, calibration curves). This is the harness every later model is
judged against.

### M6 — Poisson & Dixon-Coles Models

Independent Poisson baseline, then Dixon-Coles with time-decay
weighting and the ρ low-score correction, validated against published
reference parameter estimates (ARCHITECTURE.md §8.5).

### M7 — Extended Data Domains

xG, injuries, suspensions, weather, referee statistics, fixture
congestion. Each domain follows the M3 pattern: Protocol already
exists from M2, one concrete adapter implemented here, bronze→silver
ingestion, feature-store features added in M4's framework.

### M8 — Bayesian Hierarchical Poisson

Partial pooling across teams/leagues via PyMC, addressing the
small-sample problem (ARCHITECTURE.md §8.4). Posterior-based
uncertainty output, required by fractional Kelly sizing in M12.

### M9 — LightGBM Model

Feature engineering pipeline over the full feature store, LightGBM
training and evaluation, calibration diagnostics.

### M10 — Ensemble Model

Calibrated stacking/blending of Elo, Dixon-Coles, Bayesian, and
LightGBM outputs. This becomes the model pricing consumes.

### M11 — Pricing Layer

Implied probability extraction, overround removal (proportional and
Shin's method), expected value, and Closing Line Value tracking
(ARCHITECTURE.md §7).

### M12 — Risk Layer

Kelly and fractional Kelly sizing under model uncertainty, Monte Carlo
bankroll simulation, risk of ruin, Sharpe, Sortino, maximum drawdown,
VaR, CVaR.

### M13 — Model Registry & Experiment Tracking

Lightweight Postgres-backed registry and experiment tracking, per
ARCHITECTURE.md §8.7 — deferred until there are real models to track.

### M14 — Live Pricing / Paper Trading Loop

End-to-end pipeline from live odds ingestion through model inference,
pricing, and sized (paper) bet recommendation, with full lineage back
to the model registry.

### M15 — Monitoring, Drift Detection, CI/CD Hardening

Data freshness monitoring, model performance drift over time, and
production-grade CI/CD (deployment, not just test/lint/build).

## Explicitly out of scope until their milestone

Per the user's directive: no betting models, data ingestion, or ML
implementation before their designated milestone. M1 delivers
scaffolding only.

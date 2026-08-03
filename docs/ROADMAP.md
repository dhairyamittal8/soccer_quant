# soccer_quant — Implementation Roadmap

Status: v9 — Milestones 1-6 complete, Milestone 7 next
Companion documents: `docs/ARCHITECTURE.md`, `docs/adr/`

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
5. Interfaces may be defined a milestone ahead of their implementation where
   downstream code needs to be written against a stable contract
   (`ARCHITECTURE.md` §8.7). Behaviour may not.

## Milestones

### M1 — Project Scaffolding & Engineering Foundations *(complete)*

Repository structure, `pyproject.toml` with locked dependencies, Ruff,
Black, MyPy (strict), pytest, pre-commit, Docker + docker-compose,
Makefile, structured logging with run-scoped correlation IDs, layered
configuration system, `.env` management, and the empty-but-typed package
skeleton matching `ARCHITECTURE.md` §4.

Delivered. No data, no models, no I/O logic — by design.

### M2 — Core Domain Types & Canonical Schemas *(complete)*

The system's vocabulary. Nothing in this milestone performs I/O, calls a
network, fits a model, or computes a feature.

Scope:

- **Domain models** — shared value types, identifiers, and the exception
  hierarchy in `core/`.
- **Betting market taxonomy** — all six markets from ADR-0003 modelled so
  that illegal market/selection combinations cannot be constructed, including
  the settlement semantics (void, push, half-win) that markets 4–5 require.
  Vocabulary only; no pricing, no settlement logic.
- **Canonical schemas** — pydantic definitions for every entity in
  `ARCHITECTURE.md` §5.3, carrying the bitemporal fields (§5.4) and the
  provenance envelope, with deterministic canonical IDs.
- **Provider interfaces** — the `Protocol`s from `ARCHITECTURE.md` §5.2 that
  vendor adapters will implement. No adapter is written here.
- **Repository interfaces** — storage-layer `Protocol`s over the medallion
  zones and the metadata store. No DuckDB, Parquet, or Postgres driver
  dependency is added; in-memory fakes in the test suite prove the contracts.
- **Validation layer** — boundary validation producing accepted and
  quarantined records with reason codes, so invalid vendor data is rejected
  at the edge rather than silently coerced.
- **Unit tests** for all of the above.

Explicitly out of scope: external APIs, betting models, ML, feature
engineering, and any concrete storage backend.

Delivered as seven commits (six components plus the architecture-decision
groundwork), then passed an independent principal-engineer review before
merge: two real defects fixed (an identifier-derivation bug and a false
write-conflict on routine re-fetch — see the merge commit for detail),
plus three smaller API/hygiene gaps closed. `make check` clean; 100%
coverage on every module this milestone touches.

### M3 — First Real Data Provider & Bronze→Silver Ingestion *(complete)*

Evaluate and select one historical-results provider and one odds
provider. Implement their adapters against the M2 Protocols. Build the
bronze (raw, immutable) and silver (curated, validated) ingestion
pipeline for one competition (Premier League) as the proving ground.
Introduces the concrete storage backends and the `SecretsProvider`
environment implementation (ADR-0006), which lands with its first real
consumer.

Expect the M2 Protocols to be revised here — that is what
`ARCHITECTURE.md` §8.2 predicts, and a revision is a success, not a defect.

Delivered as five commits: dependencies; the shared HTTP transport
layer; the football-data.co.uk adapter, serving both the
historical-results and odds provider roles from one object per
ADR-0008 (Premier League match results and multi-bookmaker historical
odds); the DuckDB+Parquet and PostgreSQL storage backends (ADR-0005);
and the bronze-to-silver ingestion pipeline. The M2 Protocols needed no
revision — the chosen adapter validated the existing `DataProvider` and
storage contracts as designed. `make check` clean; 100% coverage on
every module this milestone touches except `PostgresDatasetVersionRepository`,
which is exercised by a live-Postgres `integration`-marked suite rather
than unit coverage.

`SecretsProvider` (ADR-0006) did not land: football-data.co.uk requires
no credential, so there is still no real consumer to design the
interface against. ADR-0006 already conditions its introduction on one
existing, so this is deferred rather than a gap — revisit with the
first provider or database credential M4+ actually needs. No CLI
ingest entrypoint was built either: neither this document nor any ADR
requires one for M3 completion, and `pipelines/` is scoped to be
"populated incrementally from Milestone 3 onward," not by its end.

### M4 — Feature Store (Point-in-Time Correct) *(complete)*

Feature definition registry and the `get_features(entity_ids, as_of)`
retrieval API from ARCHITECTURE.md §5.6, including the no-lookahead
enforcement and its dedicated test suite. Initial feature set: recent
form, rest days, home/away splits — enough to support the Elo and
Poisson baselines.

Delivered as five commits: `FeatureStore`/`FeatureFrame`/`PointInTimeView`
(§5.6's retrieval contract, and the primitive making its no-lookahead rule
structural rather than conventional); idempotent Gold snapshot publishing
and Bronze-query-based lineage; the `FeatureDefinition`/
`FeatureDefinitionRepository` registry, mirroring `DatasetVersion`'s
immutable-once-registered contract; the `DuckDbParquetFeatureStore` Gold
backend, partitioned by `feature_set/feature_set_version`; and an
end-to-end integration test against the real DuckDB+Parquet backends,
which surfaced and fixed a real idempotency bug in snapshot republishing.
`make check` clean; 100% coverage on every module this milestone touches.
See ADR-0009 for the three scope decisions §5.6 and §5.5 left open that
this milestone had to resolve: one store per feature definition, Gold's
partition scheme, and lineage-by-query rather than a stored row-level link.

**M4.5 — the initial feature set** (recent form, rest days, home/away
splits), delivered as three further commits on top of the infrastructure
above: `recent_form` (rolling 5- and 10-match points and goal rates),
`rest_and_scheduling` (days since last match, 14-day fixture congestion,
home/away streak, travel flag), and `home_away` (home/away points-per-match
and goals-for rate, plus the home-minus-away advantage on each) — each a
`FeatureDefinition` registered against the M4 registry and computed
through the shared `team_match_history`/`build_feature_frame` wiring in
`feature_store/features/`. All three read Silver exclusively through
`PointInTimeView`, so no-lookahead is structural, not incidental, and each
has a unit suite plus an end-to-end integration test against the real
DuckDB+Parquet Gold backend. `make check` clean; 100% coverage on every
module this work touches. This is the feature set M5's Elo/Poisson
baselines train on.

### M5 — Elo Baseline + Nautilus Integration + Backtest Engine v1 *(complete)*

Elo rating integration, the first NautilusTrader projection layer, and the
first version of the backtest engine.

This is the milestone that introduces `integrations/nautilus/` and therefore
resolves the open design problem in `ARCHITECTURE.md` §8.10: how a
fixture-market-selection maps onto Nautilus's instrument model. Also lands
here: the Gold → Nautilus catalog projection (ADR-0007) and the import-lint
rule that machine-enforces the boundary (ADR-0002). A new ADR, ADR-0010,
records the three architectural decisions that had to be resolved before the
integration could be implemented: the canonical `Prediction` artifact, the
Nautilus projection mapping, and the signal-time odds policy for backtests.

Backtests model bets against odds available at **signal time**, not closing
odds (`ARCHITECTURE.md` §8.6), and report Brier score, log loss, and
calibration curves. This is the harness every later model is judged against.

Markets: 1X2 only. Over/Under and BTTS arrive with the goals models in M6.

**Delivered as five commits:**
1. `ClubEloProvider`, a `DataProvider` adapter serving `TEAM_RATING` from
   ClubElo's free per-club Elo history endpoint, reusing the existing generic
   `ingest()` Bronze→Silver pipeline and `RecordRepository[TeamRating]` with
   no new ingestion code.
2. `elo_ratings v1`, a fixture-scoped Feature Store definition (`home_elo`,
   `away_elo`, `elo_diff`, and each side's 5-period rating trend) that
   excludes any rating whose validity period starts on or after a fixture's
   own kickoff day, so a same-day ClubElo recomputation cannot leak that
   match's own result into a "pre-match" feature. `build_feature_frame` was
   generalized from a hardcoded `(Fixture, MatchResult)` pair to a generic
   second Silver record type so `elo` could reuse the same wiring the M4.5
   feature sets already use, with no change to their own call sites.
3. ADR-0010: canonical `Prediction` artifact (`fixture_id`, canonical
   `runner`, `model_version`, `prediction_timestamp`, `predicted_probability`,
   derived `fair_odds`, `confidence`, `feature_set`, `feature_set_version`),
   plus the Nautilus mapping strategy and the signal-time odds policy.
4. `integrations/nautilus/projection.py`, which maps Match Winner predictions
   to deterministic `InstrumentId` values on a synthetic `SYNTH` venue, plus an
   AST-based import guard that fails `make lint` if `nautilus_trader` is
   imported outside `integrations/nautilus/`.
5. `backtest/engine.py` v1, which evaluates a sequence of `Prediction` objects
   against `MatchResult` outcomes and signal-time `OddsQuote` records, returns
   Brier score, log loss, and a 10-bin calibration curve, and marks any
   prediction whose pre-prediction price is unavailable as
   `price_unavailable` while still including it in probability-only metrics.

`make check` clean after each commit; 100% coverage on `core/predictions.py`,
`integrations/nautilus/projection.py`, and the M5 parts of the feature-store
and provider layers; 93% coverage on `backtest/engine.py`.

### M6 — Poisson & Dixon-Coles Models *(complete)*

Independent Poisson baseline, then Dixon-Coles with time-decay
weighting and the ρ low-score correction, validated against published
reference parameter estimates (ARCHITECTURE.md §8.5).

These are the first models producing a goal-count/scoreline distribution
rather than only 1X2 probabilities, which is what unlocks markets 2 and 3
(Over/Under 2.5, BTTS) in M11.

**Delivered as four commits:**
1. `models/poisson`, the closed-form ratio-based independent Poisson model:
   each team's home/away attack and defence strength is its own goal rate
   divided by the league-average rate for that venue side, combined into a
   fixture's expected goals (λ_home, λ_away). Built on a new, additive
   Feature Store join, `data/feature_store/features/league_history.py`
   (`league_match_history`), extending `match_history.py`'s existing
   team-scoped join to the league-wide match history the goal-count models
   need — point-in-time correct via `PointInTimeView`, same as every other
   feature module, so models consume Feature Store output exclusively (§5.6).
2. `models/dixon_coles`, the bivariate Poisson with the τ low-score
   correction and exponential time-decay weighting, jointly fitting attack,
   defence, home-advantage, and ρ by maximizing a weighted log-likelihood
   via `scipy.optimize` (added as a dependency for this milestone's
   numerical fitting need, per §8.2's incremental-dependency rule — Commit
   1 needed none). τ is validated against Dixon & Coles (1997)'s published
   closed-form equations directly; `fit` is validated by recovering known
   ground-truth parameters from synthetic data sampled from the model's own
   generating process with a fixed seed, since the original paper's dataset
   is not available in this environment (§8.5's evidentiary bar, met on
   reproducible synthetic data instead).
3. `models/scoreline_matrix`, the joint scoreline probability grid (§6.1's
   full model-layer requirement across all four v1 markets) built from a
   pair of expected goals and an optional τ correction — one builder shared
   by both models (ρ=0.0 for Poisson's independence assumption) — exposing
   Match Winner, Over/Under, Both Teams To Score, and Correct Score
   probabilities, the last as the grid itself keyed by the existing
   `core.types.Score`.
4. `models/evaluation` (plus `models/metrics` for the Ranked Probability
   Score and `models/elo_baseline`, a lightweight ordinal-logistic
   comparison baseline over the existing `elo_diff` feature — explicitly
   not the dynamic Elo rating model §6 reserves for `models/elo/`'s own
   future milestone): calibration and evaluation of the Poisson and
   Dixon-Coles models against each other, against the bookmaker's own
   (proportionally de-vigged) implied probabilities, and against the Elo
   baseline, reusing `backtest.engine.evaluate` (M5) directly for Brier
   score, log loss, and the calibration curve rather than duplicating them.

`make check` clean after each commit; 100% coverage on every module this
milestone touches. Two real numerical bugs were found and fixed while
validating against synthetic data: an overflowing `sigmoid` in the Elo
baseline's fit, and a source probability that can legitimately underflow to
exactly 0.0, which the canonical `Prediction` schema's `predicted_probability
> 0` constraint rejects — floored at the `Prediction`-construction boundary,
mirroring `backtest.engine`'s own epsilon clamp.

No CLI entrypoint or `pipelines/` wiring was built — as with M3, neither
this document nor any ADR requires one for M6 completion, and the milestone's
capability is proven by its test suite (including an integration test that
runs all four probability sources through the same harness end to end),
matching the precedent M3 and M4 set for capability-without-CLI milestones.

### M7 — Extended Data Domains

xG, injuries, suspensions, weather, referee statistics, fixture
congestion. Each domain follows the M3 pattern: Protocol already
exists from M2, one concrete adapter implemented here, bronze→silver
ingestion, feature-store features added in M4's framework.

### M8 — Bayesian Hierarchical Poisson

Partial pooling across teams/leagues via PyMC, addressing the
small-sample problem (ARCHITECTURE.md §8.4). Posterior-based
uncertainty output, which is what eventually allows M12 to size from the
posterior rather than from a point estimate (ADR-0004).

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

Market rollout per ADR-0003: **Match Winner (1X2), then Over/Under 2.5, then
BTTS.** Asian Handicap and Draw No Bet follow once these three are priced and
calibrated; Correct Score is future work. Settlement semantics (void on Draw
No Bet, push and half-win/half-lose on Asian Handicap lines) are implemented
here against the M2 taxonomy.

### M12 — Risk & Staking Layer

Staking policies behind one interface — full Kelly, 50% Kelly, **25% Kelly
(default)**, flat staking, and custom (ADR-0004) — with the Kelly fraction as
configuration rather than code. Monte Carlo bankroll simulation, risk of ruin,
Sharpe, Sortino, maximum drawdown, VaR, CVaR.

The independent risk gate lands here: staking proposes, risk disposes, and
risk rules are pure objects over our own types that `integrations/nautilus/`
wires into the engine's non-bypassable event path (`ARCHITECTURE.md` §3.1).
Correlation rules must treat multiple markets on the same fixture as
correlated exposure, not diversification.

### M13 — Model Registry & Experiment Tracking

Lightweight Postgres-backed registry and experiment tracking, per
ARCHITECTURE.md §8.7 — deferred until there are real models to track.

### M14 — Live Pricing / Paper Trading Loop

End-to-end pipeline from live odds ingestion through model inference,
pricing, and sized (paper) bet recommendation, with full lineage back
to the model registry. Paper and live exchange credentials are separate
accounts by construction (ADR-0006), not a config flag.

### M15 — Monitoring, Drift Detection, CI/CD Hardening

Data freshness monitoring, model performance drift over time, and
production-grade CI/CD (deployment, not just test/lint/build).

## Explicitly out of scope until their milestone

No betting models, data ingestion, or ML implementation before their
designated milestone. M2 delivers vocabulary and interfaces only.

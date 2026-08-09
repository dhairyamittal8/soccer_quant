# soccer_quant — Implementation Roadmap

Status: v18 — Milestones 1-15 complete, every milestone this document
currently names. The research-and-sizing platform is whole (data,
features, models, pricing, staking, and risk), the operational layer has
a citable model registry, the live/paper trading loop has an
operator-facing terminal watching it end to end with genuinely
self-consistent risk-gate exposure (ADR-0015), and the platform now has
data freshness monitoring, model-performance drift detection, and a real
CI/CD pipeline that lints/formats/type-checks/tests every change and
publishes the production Docker image to GHCR on `main`/version tags.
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

### M7 — Extended Data Domains *(complete)*

xG, injuries, suspensions, weather, referee statistics, fixture
congestion. Each domain follows the M3 pattern: Protocol already
exists from M2, one concrete adapter implemented here, bronze→silver
ingestion, feature-store features added in M4's framework.

**Delivered as six commits plus three maintenance commits:**

1. `UnderstatProvider`, a `DataProvider` adapter serving `MATCH_TEAM_STATS`
   from Understat's embedded per-match JSON, through the existing generic
   `ingest()` Bronze→Silver pipeline with no new ingestion code.
2. `xg_form v1` — rolling xG/xGA form, finishing and defensive efficiency
   (goals versus expected goals), and xG trend. This is the first feature
   set needing *two* secondary Silver types at once (`MatchTeamStats` and
   `MatchResult`), which `build.build_feature_frame`'s one-other-type
   generic cannot express, so it has its own build wiring over the shared
   `assemble_feature_frame` (see maintenance commit 1).
3. `FplProvider` serving `PLAYER_AVAILABILITY` from the Fantasy Premier
   League bootstrap endpoint, plus `player_availability v1` — a squad's
   injured, suspended and doubtful counts, the unavailable total, and
   `squad_continuity_14d`, how settled the squad's availability picture is
   over the preceding fortnight.
4. `OpenMeteoProvider` serving `WEATHER_OBSERVATION` from Open-Meteo's
   historical archive, plus `weather_impact v1` — matchday temperature,
   wind, precipitation and humidity at the venue, and the high-wind and
   wet-pitch flags derived from them.
5. `REFEREE_MATCH_STATS` added to the existing football-data.co.uk adapter
   (ADR-0008's single dataset-parameterised port earning its keep: one more
   dataset, no new adapter), plus `referee_form v1` — matches officiated,
   a referee's average yellow cards, red cards and fouls per match, and
   their home card bias.
6. Pre-match market features. football-data.co.uk publishes *two* odds
   snapshots per bookmaker, documented in its own `notes.txt`: a
   pre-closing set (`B365H`) and, from the 2019-2020 file onward, a closing
   set (`B365CH`). The adapter previously parsed only the pre-closing
   columns and stamped them at kickoff — which mislabelled an early price
   as the closing line, and is the concrete cause of the "may produce no
   eligible quote for a pre-kickoff prediction" consequence ADR-0010
   records. Both snapshots are now emitted as two observations in one
   `OddsQuote` series, which is the shape `schemas/odds.py` was designed
   for and which ADR-0010 anticipated ("the selector is intentionally a
   time-series query so it works unchanged when a provider supplies earlier
   quote snapshots"), so no ADR needed revising. On top of that,
   `market_odds v1`: de-vigged consensus probabilities, mean overround,
   best available price per selection, cross-bookmaker probability
   dispersion, book count, and favourite margin.

**Fixture congestion** was already delivered by M4.5's
`rest_and_scheduling` (`fixture_congestion_14d`, days since previous
match, home/away streak, travel flag) and is not duplicated here.

**The pre-closing odds timestamp is an approximation, and is documented as
one.** football-data.co.uk publishes a collection *schedule* — "betting
odds for weekend games are collected Friday afternoons, and on Tuesday
afternoons for midweek games" — but never a per-row timestamp.
`_pre_closing_observed_at` takes the most recent documented collection
point strictly before kickoff, which reproduces the weekend/midweek split
from the calendar alone without having to classify fixtures. It is always
strictly before kickoff and is a pure function of kickoff, so re-ingesting
a season file derives the same `OddsQuote` identity rather than minting
duplicates. The whole of the approximation is one constant,
`_COLLECTION_LOCAL_TIME` (the chosen midpoint of "afternoon"); nothing
downstream should read a pre-closing `observed_at` as accurate to better
than a few hours.

**Three things this milestone deliberately did not build,** despite each
being adjacent to what it did: *line movement* between the two snapshots
(real data, but the closing snapshot is observed at kickoff, so a movement
feature is unavailable at every instant a pre-match model could use it);
*steam moves* (need intra-day tick data that two snapshots per fixture
cannot express, and no approximation of the timestamps changes that); and
*Closing Line Value* (a property of a bet rather than a fixture, and M11
pricing scope per `ARCHITECTURE.md` §7). Each is recorded in
`market_odds`'s own module docstring so the reasoning survives next to the
code.

**Three maintenance commits** landed alongside: extracting
`assemble_feature_frame` from `build_feature_frame` so `xg_form` could
share the register/loop/validate wiring rather than duplicate it;
developer documentation for the xG feature pipeline
(`docs/FEATURE_STORE_XG_PIPELINE.md`); and property-style invariant tests
for `scoreline_matrix` and `metrics`. The milestone-completion commit
additionally consolidated six copies of an in-memory
`FeatureDefinitionRepository` test fake onto one shared fixture (-157
lines) and added `test_definition_consistency.py`, which checks the
invariants no single feature module's suite can see: no two feature sets
sharing a `(name, version)` Gold partition, and every definition's
`created_at` stable across reconstruction.

The M2 vocabulary needed only additive extension, as §8.2 predicts and
neither requiring an ADR: `DatasetType` gained `PLAYER_AVAILABILITY` and
`REFEREE_MATCH_STATS` (`TEAM_MATCH_STATS` and `WEATHER` were already
there), and `EntityType` gained `PLAYER_AVAILABILITY`, `REFEREE`, and
`REFEREE_MATCH_STATS`. No existing member changed meaning, no `Protocol`
signature changed, and no ADR was superseded. No CLI entrypoint or
`pipelines/` wiring was built, matching the precedent M3, M4, and M6 set.

`make check` clean after each commit; 100% coverage on every module this
milestone touches.

### M8 — Bayesian Hierarchical Poisson *(complete)*

Partial pooling across teams/leagues via PyMC, addressing the
small-sample problem (ARCHITECTURE.md §8.4). Posterior-based
uncertainty output, which is what eventually allows M12 to size from the
posterior rather than from a point estimate (ADR-0004).

**Delivered as two commits:**

1. `models/bayesian`, the hierarchical Poisson itself: attack/defence
   strength per team, non-centered (`attack[i] = attack_raw[i] *
   attack_pool_sd`, the standard fix for the funnel-shaped posterior
   geometry hierarchical models are prone to — Betancourt & Girolami 2013)
   with the two pooling standard deviations estimated from data rather
   than fixed, fit by PyMC's NUTS sampler. `BayesianHierarchicalPoissonPosterior`
   keeps full posterior samples, not only summaries, so §6's stated reason
   this model exists ("a full posterior... for fractional Kelly sizing")
   is actually true of what `fit` returns; `expected_goals` still exposes
   a posterior-mean point estimate so it composes with
   `scoreline_matrix.build`/`models.evaluation` exactly like
   `PoissonModel`/`DixonColesParameters`, and `expected_goals_samples` is
   the uncertainty-aware counterpart for M12's future posterior-based
   staking (ADR-0004) to consume without refitting. `fit` raises if too
   large a fraction of post-tuning draws diverge, the MCMC analogue of
   `dixon_coles.fit`'s optimizer `result.success` check. Pooling is across
   teams within one fit, not yet across leagues — M3 scoped ingestion to a
   single league, so there is no second league's data to pool against yet,
   and the pooling hyperparameters are already estimated from data, so a
   `league_id` grouping level can be added later without restructuring
   this one. Validated (§8.5) by recovering the *direction and ranking* of
   known ground-truth parameters from synthetic data, plus a dedicated
   test proving the actual point of the milestone: a team with two matches
   pools more strongly toward the shared mean than a team with a full
   round-robin's worth of matches carrying the identical true signal.
2. An integration test evaluating the fitted model through the same M5
   backtest harness M6's four probability sources already share
   (`models.evaluation.evaluate_match_winner_source`, unchanged), proving
   `ARCHITECTURE.md` §6's "evaluated primarily on calibration... not
   accuracy" requirement holds for this model too.

Dependencies: `pymc>=6.2.0`, plus `numba>=0.65,<1` pinned explicitly and
ahead of pytensor's own unpinned transitive requirement — the
unconstrained resolver's default pick (a pre-release) was incompatible
with the numpy version it co-resolved with. mypy override added for
`pymc`/`pytensor`/`arviz`, matching the existing `nautilus_trader`
precedent (no typing stubs; exercised at runtime by the model's own test
suite instead).

`make check` clean after each commit; 100% coverage on `models/bayesian/`.

### M9 — LightGBM Model *(complete)*

Feature engineering pipeline over the full feature store, LightGBM
training and evaluation, calibration diagnostics.

**Delivered as four commits:**

1. `models/gbm/dataset.build_training_frame`, the feature engineering
   pipeline: one wide, point-in-time-correct row per fixture, joined from
   every Feature Store definition legitimately resolvable before
   kickoff — the first model consumer to read the Feature Store's
   engineered output directly rather than raw match history. Team-scoped
   sets (`recent_form`, `rest_and_scheduling`, `home_away`, `xg_form`,
   `player_availability`) are queried once per team and split into
   `home_team_`/`away_team_`-prefixed columns; fixture-scoped sets (`elo`,
   `weather_impact`, `market_odds`) are used unprefixed. `referee_form` is
   deliberately excluded: its `referee_id` join key is only known from the
   post-match `RefereeMatchStats` record, and no provider supplies a
   pre-match assignment, so including it would mean resolving a training
   row's join key from the very outcome a real pre-match prediction cannot
   see. Missing values are `NaN`, left for LightGBM's native per-split
   handling rather than imputed; schema is declared from each source's own
   `FeatureDefinition` rather than inferred from data.
2. `models/gbm/model`, the 3-class Match Winner classifier: trained
   through LightGBM's core `Dataset`/`Booster` API (`lgb.train`) rather
   than its scikit-learn-compatible wrapper, matching every other
   iteratively-fit model in this codebase calling its own fitting library
   directly. `predict` returns `MatchWinnerProbabilities`, the same
   interface shape `elo_baseline.EloBaselineParameters.predict` uses for
   the same reason — no expected-goals intermediate to build one from.
   `deterministic=True` + `force_row_wise=True` + a fixed seed give it the
   same reproducibility bar every other `fit` in this codebase meets.
3. Evaluation integration: LightGBM evaluated alongside Poisson,
   Dixon-Coles, the bookmaker's own implied probabilities, and the Elo
   baseline through the unchanged M5 backtest harness
   (`models.evaluation.evaluate_match_winner_source`) — proving the "same
   interface" claim end to end, with its own inputs built from two *real*
   Feature Store definitions (`recent_form`, `elo_ratings`) rather than
   faked ones. Test-only commit; the harness needed no change to accept a
   sixth source, matching M8's own precedent. Calibration diagnostics
   (Brier score, log loss, the 10-bin calibration curve) are exactly what
   M5's `evaluate()` already returns — nothing new was built for this
   line of the milestone's scope.
4. Milestone completion: a small cleanup (an unused `_PROBABILITY_CLAMP`
   constant in `predict`'s clamp logic, whose docstring described a
   tolerance check the code never implemented — removed, with its
   rationale moved to an inline comment at the actual `np.clip` call).

Dependencies: `lightgbm>=4.7.0`. On macOS its compiled extension needs the
OpenMP runtime at import time (`brew install libomp`) — not something `uv
sync` can install, noted inline in `pyproject.toml` since a fresh clone
hits a `dlopen` error at test collection without it. No mypy override
needed — `lightgbm` ships a `py.typed` marker, unlike `pymc`/`nautilus
_trader`.

**Not built, and explicitly not this milestone's job:** the
isotonic-regression/Platt-scaling recalibration `ARCHITECTURE.md` §6
describes for the ensemble. LightGBM's raw multiclass softmax output is
already a valid probability triple by construction; combining multiple
models' raw output after the fact is M10's own commit.

`make check` clean after each commit; 100% coverage on `models/gbm/`.

### M10 — Ensemble Model *(complete)*

Calibrated stacking/blending of Elo, Dixon-Coles, Bayesian, and
LightGBM outputs. This becomes the model pricing consumes.

**Delivered as two commits**, after re-confirming against this section and
every `ARCHITECTURE.md` §6/ADR reference before each that no third
component was left undefined:

1. `models/ensemble/model.py`, the stacking model itself. §6 offers two
   named alternatives per half of "calibrated stacking/blending... isotonic
   regression or Platt scaling on held-out data" without picking one;
   resolved before writing code (stacking over blending, Platt scaling
   over isotonic regression — isotonic regression is inherently 1-D and
   cannot take four sources' probabilities as input directly, while Platt
   scaling generalizes to a multi-source logistic combiner naturally). The
   result is a diagonal softmax stacking model: each output category's
   logit is a linear combination of only the four sources' own probability
   for that same category — the literal generalization of Platt scaling's
   one-score-in-one-probability-out shape to *n* scores of the same
   category, not a dense 12-input multinomial classifier reinventing what
   each source's own softmax already encoded internally. Identifiability
   resolved by fixing AWAY as the reference category (weights and
   intercept exactly `0.0`), the same shape of non-identifiability
   `dixon_coles.model.fit`'s docstring describes for attack/defence,
   resolved the same way. Fit via `scipy.optimize.minimize` (`Nelder-Mead`),
   matching `elo_baseline`'s choice, with a small L2 penalty on the source
   weights added after a prototype run surfaced a real failure mode: an
   unregularized fit against a near-perfectly-informative source has no
   finite maximum-likelihood optimum, so the optimizer diverges to an
   arbitrarily large, non-generalizing weight rather than failing loudly —
   the same failure mode Platt's original 1999 paper is itself regularized
   against.
2. Evaluation integration: the fitted ensemble evaluated alongside its
   four individual sources through the unchanged M5 backtest harness,
   proving the "calibrated... on held-out data" requirement empirically
   rather than asserting it. This needed a genuine third time window, not
   the two-window train/eval split every prior evaluation-integration test
   (M6/M8/M9) uses — the ensemble is itself a fitted model, and "held out"
   for it specifically means fixtures none of the four base models were
   themselves trained on, so a second, disjoint window computes those four
   already-fixed models' predictions to fit the ensemble's stacking
   weights, and a third evaluates the result. Caught and fixed before
   committing: an early draft would have silently starved LightGBM's
   `recent_form` feature to `NaN` across that second and third window (an
   empty results repository passed to `recent_form.compute` instead of the
   real one) — the same gap `test_m9_evaluation_integration.py`'s own
   `elo_ratings` source fell into (a rating dated after the cutoff that
   mattered). Fixed, with a direct non-NaN assertion added so it cannot
   regress silently.

No third component was found in `ROADMAP.md`, `ARCHITECTURE.md`, or any
ADR beyond the stacking model and its calibration validation — re-checked
explicitly before starting a third commit, per this milestone's own rule
against pulling M11 scope ("this becomes the model pricing consumes")
forward. `models/ensemble/`'s `predict` interface is intentionally
source-name-agnostic (`Mapping[str, MatchWinnerProbabilities]`), so no
change was needed to accept it as a sixth `models.evaluation
.evaluate_match_winner_source` participant.

`make check` clean after each commit; 100% coverage on `models/ensemble/`.

### M11 — Pricing Layer *(complete)*

Implied probability extraction, overround removal (proportional and
Shin's method), expected value, and Closing Line Value tracking
(ARCHITECTURE.md §7).

Market rollout per ADR-0003: **Match Winner (1X2), then Over/Under 2.5, then
BTTS.** Asian Handicap and Draw No Bet follow once these three are priced and
calibrated; Correct Score is future work. Settlement semantics (void on Draw
No Bet, push and half-win/half-lose on Asian Handicap lines) are implemented
here against the M2 taxonomy.

**Delivered as four commits:**

1. `pricing/overround.py`: implied probability extraction
   (`raw_implied_probabilities`) and both overround-removal methods
   §7 names — proportional (the simplest, and the one every existing
   comparator in this codebase already used) and Shin's (1992, 1993),
   solving for the insider-trading proportion `z` and the resulting
   probabilities jointly via `scipy.optimize.brentq`. Market-agnostic by
   design: both operate on a bare `Sequence[DecimalOdds]`, one price per
   selection in a book of any size >= 2, so the same functions serve
   Match Winner's 3-way book and Over/Under's and BTTS's 2-way books
   without a market-specific branch. Validated against
   [mberk/shin](https://github.com/mberk/shin)'s own published worked
   examples (§8.5's evidentiary bar), not merely "it runs".
2. `pricing/expected_value.py`: `expected_values`, pairing a model's own
   probability with a book's raw prices to produce `market_probability`
   (via Commit 1's overround removal), `edge`
   (`model_probability - market_probability`), and the actual
   `expected_value` (`model_probability * price - 1`) per selection. The
   payout side is non-negotiable raw price — a de-vigged "fair"
   probability is not a price anyone will pay at, so it cannot enter a
   payout calculation; only `market_probability`/`edge` depend on
   Commit 1's devigging.
3. `pricing/clv.py`: `track_closing_line_value`, built directly on the M5
   backtest engine rather than duplicating any of it — its input is
   `backtest.engine.PredictionOutcome`, whose `signal_time_quote` already
   resolved the ADR-0010 signal-time price and bookmaker. The closing
   price is the latest same-fixture/runner/bookmaker `OddsQuote` observed
   strictly before kickoff, the one definition `schemas/odds.py` reserves
   for it ("Closing price is derived — the last observation before
   kickoff — rather than stored"). `clv = signal_price / closing_price - 1`
   on the raw price, mirroring Commit 2's payout-side rule; positive means
   the bettor's price beat the close, the primary metric §7 names for
   genuine edge over short-run P&L.
4. `pricing/settlement.py`: `settle`/`settle_outcome`/`settle_outcomes`,
   resolving a `Prediction`'s runner against a `MatchResult` and computing
   the return on a staked bet, for the three markets ADR-0003 actually
   prices in v1. All three resolve `core.markets.SettlementRule.WIN_LOSE` —
   Match Winner and BTTS by definition, Over/Under only because 2.5 is
   v1's sole line and a half line cannot push — so this commit settles
   `WIN_LOSE` only, gated by two checks against the M2 taxonomy itself
   (`Market.phase is MarketPhase.V1`, rejecting Asian Handicap/Draw No Bet
   outright even where a specific line would itself reduce to `WIN_LOSE`;
   `Market.settlement_rule is SettlementRule.WIN_LOSE`, rejecting a v1
   runner fed a line this module cannot settle) rather than a hand-written
   market-type list that could drift from `core.markets`. `settle_outcome`
   reuses a `PredictionOutcome` directly for the Match Winner case
   `backtest.engine.evaluate` actually produces; `settle` accepts a
   prediction/price/result directly for Over/Under and BTTS, which
   `evaluate()` does not evaluate (M5's own documented scope).

**Void on Draw No Bet and push/half-win/half-lose on Asian Handicap were
not implemented, correcting this section's original wording.** Both are
real `SettlementRule` members the M2 taxonomy already declares, and
`settlement.py`'s two-check design (phase, then settlement rule) is built
so widening it to them is additive, not a rewrite — but Asian Handicap and
Draw No Bet are themselves `MarketPhase.LATER`, out of v1's own scope per
this section's first paragraph and ADR-0003. Implementing their settlement
math ahead of pricing either market would be exactly the "no betting
models before their designated milestone" the roadmap's governing rules
forbid; it is real work for whichever milestone prices them.

`make check` clean after each commit; 100% coverage on `pricing/overround.py`,
`pricing/expected_value.py`, `pricing/clv.py`, and `pricing/settlement.py`.
Test-fixture cleanup at completion: `tests/integration/pricing/`'s
`InMemoryRecordRepository` fake and its `Fixture`/`MatchResult` builders had
been duplicated identically across the CLV and settlement integration
suites; consolidated into one local `conftest.py`, the same move M7's
completion commit made for a `FeatureDefinitionRepository` fake duplicated
across six files.

### M12 — Risk & Staking Layer *(complete)*

Staking policies behind one interface — full Kelly, 50% Kelly, **25% Kelly
(default)**, flat staking, and custom (ADR-0004) — with the Kelly fraction as
configuration rather than code. Monte Carlo bankroll simulation, risk of ruin,
Sharpe, Sortino, maximum drawdown, VaR, CVaR.

The independent risk gate lands here: staking proposes, risk disposes, and
risk rules are pure objects over our own types that `integrations/nautilus/`
wires into the engine's non-bypassable event path (`ARCHITECTURE.md` §3.1).
Correlation rules must treat multiple markets on the same fixture as
correlated exposure, not diversification.

**Delivered as four commits:**

1. `risk/staking.py`: the `StakingPolicy` interface and ADR-0004's four
   implementations — `FullKelly`, `FractionalKelly` (25% default), and
   `FlatStaking`, plus the "custom" extensibility a structural `Protocol`
   gives for free. Builds on M11 by taking a
   `pricing.expected_value.ExpectedValue` directly rather than re-deriving
   edge: the classic decimal-odds Kelly fraction
   `f* = p - (1-p)/(price-1)` is algebraically
   `expected_value / (price - 1)` once `expected_value` is expanded to
   `p*price - 1` (§7's own definition), so staking reshapes the number M11
   commit 2 already produces instead of computing a second, potentially
   diverging one. `f*` is proven `<= 1` for any valid probability/price in
   the module docstring, so only the lower bound (a non-positive edge)
   needs clamping. `StakingPolicy` is the domain layer's first
   `runtime_checkable Protocol` — `models/` and `pricing/` swap
   implementations via a plain `Callable` parameter
   (`expected_values`' own `devig` argument) because those choices are
   closed and first-party; staking is the first concept an ADR explicitly
   requires *arbitrary, externally-supplied* implementations to satisfy,
   which is what earns the heavier interface. The Kelly fraction lives in
   `config.settings.StakingSettings`, making it configuration rather than
   code per §7.1's own non-negotiable property.
2. `risk/simulation.py`: Monte Carlo bankroll simulation and Risk of Ruin,
   in two modes sharing one bankroll-stepping primitive.
   `replay_bankroll` is deterministic — it walks a real, already-settled
   `SettledBet` sequence using its actual historical outcome, re-sizing
   under whatever policy is passed in, which is exactly ADR-0004's
   "backtests should report results across policies... on the same bet
   sequence." `monte_carlo_bankroll_simulation` is stochastic, drawing a
   fresh win/lose per opportunity from `model_probability` across many
   independent paths, because Risk of Ruin asks for the *distribution* of
   possible trajectories, not a replay of the one history that happened —
   which is why `evaluations_from_settled_bets` deliberately extracts only
   `model_probability` and `price` from a settled bet and never `.won`.
   Ruin is bankroll reaching a configurable threshold, checked after every
   bet, and a path stops there: not an invented rule, but one Commit 1
   already enforces, since every `StakingPolicy` raises on a non-positive
   bankroll.
3. `risk/metrics.py`: the five portfolio metrics §7 names — Sharpe (1966),
   Sortino (Sortino & van der Meer 1991), maximum drawdown, VaR, and CVaR
   (expected shortfall, Rockafellar & Uryasev 2000) — each a specific,
   citable convention rather than an arbitrary one, and exactly these five.
   Two return series feed them on purpose: realized per-bet ROI from a
   completed backtest, and simulated per-path ROI from Commit 2's own
   distribution. Maximum drawdown is different in kind — it needs a
   cumulative equity curve, not a return series — so it accepts either
   `BankrollPath.bankroll_history` or `equity_curve_from_settled_bets`
   directly, and explicitly accepts a bankroll of exactly zero (a 100%
   drawdown), since that is precisely what Commit 2's ruin threshold
   produces and the case the metric most needs to report rather than
   reject.
4. `risk/gate.py`: `Order`, `Position`, and `RiskLimit` — exactly the three
   types §3.1 names — plus the `RiskGate`/`RiskRule` evaluation it
   promises, pure and engine-independent, with no `nautilus_trader` import
   (the existing AST import-boundary guard passes unchanged; wiring a gate
   into a real engine's event path remains `integrations/nautilus/`'s own
   later work). `FixtureCorrelationLimit` is this section's own correlation
   rule: it caps total staked exposure to one fixture, summed across every
   market already open on it, so a Match Winner stake and an Over/Under
   stake on the same fixture are one pool of risk against one event rather
   than two independently-limited, diversified positions —
   `positions_from_orders` builds that per-fixture view, which is what
   makes the correlation visible to the rule at all. `RiskGate.evaluate`
   takes the minimum across every rule *and* the order's own proposed
   stake, so a rule can only shrink or veto, never enlarge: ADR-0004's "no
   policy... can size its own way past a risk limit," applied to the gate's
   own rules too.

**Posterior-based sizing was not built, and is not this milestone's job.**
ADR-0004 records it as "strictly better in principle, and reachable
later," explicitly rejected as the *default* in favour of a 25% fraction,
and conditions revisiting on "live calibration data... over a meaningful
sample." M8's `expected_goals_samples` already exposes the posterior a
future policy would consume without refitting, and `StakingPolicy` is
pluggable precisely so adding one is a new implementation rather than a
redesign — but building it now would be sizing against a fraction ADR-0004
says to revisit against evidence that does not exist yet.

`make check` clean after each commit; 100% coverage on `risk/staking.py`,
`risk/simulation.py`, `risk/metrics.py`, and `risk/gate.py`.
Test-fixture cleanup at completion: `tests/integration/risk/`'s
`InMemoryRecordRepository` fake and its `MatchResult`/`OddsQuote`/
`Prediction` builders had been duplicated byte-identically across the
simulation and metrics integration suites; consolidated into one local
`conftest.py`, the same move M11's and M7's completion commits each made.
One test file was named `test_risk_metrics.py` rather than
`test_metrics.py`, since test directories carry no `__init__.py` and
pytest's default import mode therefore requires unique module basenames
across the whole tree (`tests/unit/models/test_metrics.py` already exists).

### M13 — Model Registry & Experiment Tracking *(complete)*

Lightweight Postgres-backed registry and experiment tracking, per
ARCHITECTURE.md §8.7 — deferred until there are real models to track.
Five models later (M6's Poisson and Dixon-Coles, M8's Bayesian, M9's
LightGBM, M10's ensemble), there are, and §8.8's requirement that "every
model artifact records its exact data version, config, and random seed"
is what this milestone finally makes true: before it, a `model_version`
was a free-text string a caller picked by hand, with nothing recording
what produced it.

**Delivered as five commits:**

1. `experiment/ports.py` and `registry/ports.py`: the two Protocols and
   their frozen value objects, interfaces before backend — the same
   staging M2's `data/storage/ports.py` went through before M7's
   concrete backends. `ExperimentRun` carries what §8.8 requires
   (`dataset_version_id`, `feature_set_version`, `config`,
   `random_seed`, `metrics`, timestamps, status);
   `ModelRegistryEntry` carries `model_version`, `model_family`,
   `experiment_run_id`, and an opaque `artifact_uri`. Recorded as
   **ADR-0011**, whose central decision is that these are *two*
   Protocols rather than one: `ExperimentTracker` records every
   training attempt, `ModelRegistry` only the subset promoted, and a
   registry entry references its producing run rather than
   duplicating its fields — a registry entry that could disagree with
   its own run about its seed is exactly the self-inconsistency
   `ImmutabilityError` exists to prevent elsewhere in this codebase.
2. `experiment/postgres.py` and `registry/postgres.py`: the concrete
   backends, following `data/storage/postgres.py`'s established shape
   exactly — one short-lived connection per method, `CREATE TABLE IF
   NOT EXISTS` on construction, `ImmutabilityError` on a conflicting
   re-write and a no-op on an identical one. `config`/`metrics` are
   `JSONB`. No `FOREIGN KEY` on `experiment_run_id`, documented in the
   module as deliberate: the two repositories are independently
   constructible, and a real constraint would couple one class's
   schema initialization to the other's table existing. Proven against
   a real Postgres per ADR-0005's standing rule against SQLite (or any
   other) stand-in, skipped rather than failed where none is reachable.
3. `models/tracking.py`: `track_training_run`, one generic function
   wrapping the *existing* fit/evaluation flow rather than a parallel
   training pipeline. The caller composes its own real `fit()` and
   `evaluate_match_winner_source()` calls into a zero-argument
   callable; this function only times it and records the outcome —
   `COMPLETED` with the returned metrics, or `FAILED` with empty
   metrics and the original exception re-raised unchanged. A failed
   attempt is a real event §8.8's audit trail should show, so it is
   recorded and then let through, never swallowed. No model-specific
   import (no `lightgbm`, no `pymc`) enters the module: it knows about
   `ExperimentTracker` and nothing else, which is why it serves all
   five model families without a branch for any of them.
4. `registry/promotion.py`: `promote`/`promote_run_id`/
   `derive_model_version` — the one place a `model_version` comes into
   existence. Only a `COMPLETED` run may be promoted (`DomainError`
   otherwise: a `model_version` behind a model that never finished
   training would let every `Prediction` citing it claim a provenance
   that does not exist). `derive_model_version` gives the default
   binding `"{model_family}-{run_id}"` — deterministic and derived
   from the run itself, no clock and no counter, the same principle
   `core/identifiers.py` uses deriving canonical IDs from natural
   keys — and an explicit `model_version` overrides it, matching the
   free-text names existing sources already use. Re-promoting an
   identical promotion returns the entry already registered, including
   its original `registered_at`; without that identity check a caller
   retrying would collide with itself purely on a second clock
   reading, which is a different event from the genuine conflict
   `ModelRegistry.register` exists to catch.
5. This documentation commit.

**`run_id` and `model_version` are deliberately separate identifiers**,
joined by `ModelRegistryEntry.experiment_run_id`. `run_id` names one
training *attempt*, promoted or not — most are not, which is the whole
reason ADR-0011 keeps the two Protocols apart. `model_version` names one
*promoted* model and is the string `core.predictions.Prediction` cites.
Every entry names exactly one run, so "what produced the model behind
this Prediction" is two lookups
(`registry.require(model_version).experiment_run_id`, then
`tracker.require(run_id)`) landing on the exact dataset version, config,
and seed. The reverse is not constrained unique and is not claimed to
be: one run may be promoted under a second `model_version` — a rename, a
re-publication — with both entries truthfully citing it.

**Not implemented here, and each for a stated reason.** No artifact blob
storage: `artifact_uri` stays the opaque pointer ADR-0011 defined, never
opened or validated, because choosing where a serialized model lives
ahead of a concrete consumer is the premature infrastructure §8.7 warns
against — M14 is that consumer. No "current production model" concept:
`ModelRegistry.latest()` returns the most recently *registered* entry for
a family and explicitly is not a promotion/rollback mechanism, carrying
the same caveat `DatasetVersionRepository.latest()` already does. No
MLflow, Weights & Biases, or TensorBoard — §8.7's own guidance is that a
lightweight Postgres-backed implementation is acceptable before reaching
for heavier infrastructure, and nothing here has yet outgrown it.

`make check` clean after each commit; 100% coverage on
`experiment/ports.py`, `registry/ports.py`, `models/tracking.py`, and
`registry/promotion.py`, with the two `postgres.py` backends at 100%
wherever a real Postgres is reachable. The M13 test suites each define
their `ExperimentTracker`/`ModelRegistry` fakes locally rather than
sharing them, unlike M11's and M12's completion-commit consolidations:
those consolidated duplicates *within* one directory, which a
`conftest.py` can serve, whereas M13's fakes are spread across
`tests/unit/experiment/`, `tests/unit/models/`, `tests/unit/registry/`,
and two integration directories — and the root `conftest.py`'s own rule
is that shared *classes* deliberately do not live there, "so that a fake
grown for one test cannot quietly change the meaning of another."

### M14 — Live Pricing / Paper Trading Loop *(complete)*

End-to-end pipeline from live odds ingestion through model inference,
pricing, and sized (paper) bet recommendation, with full lineage back
to the model registry. Paper and live exchange credentials are separate
accounts by construction (ADR-0006), not a config flag.

**Delivered as five code commits plus this documentation commit:**

1. Live pricing loop core — predictions in, sized and risk-disposed paper
   bet recommendations out, each carrying full lineage back to the model
   registry (`pipelines/live_pricing.py`).
2. `ReplayOddsProvider` and the live event stream: a `StreamingDataProvider`
   port alongside the existing pull `DataProvider`, and one in-process,
   synchronous `EventBus` (`streaming/`, **ADR-0012**) — the transport a
   real vendor feed and this milestone's own deterministic replay share
   identically at the port boundary.
3. `LiveTradingLoop` (`pipelines/live_loop.py`): fully event-driven, odds
   in, recommendations out, with no polling loop and no timer of its own —
   an odds event arriving *is* the trigger.
4. The live trading dashboard: an in-process `Textual` terminal subscribed
   directly to the same `EventBus` (`terminal/`, **ADR-0013**), reading
   only the two topics with a real producer (`Topic.ODDS`,
   `Topic.RECOMMENDATION`) and composing every panel from `risk`/`pricing`
   modules already built rather than reimplementing any of them. Followed
   same-day by a manual QA pass against a real replay under sustained load
   that found and fixed seven real defects — a nonsense system-health
   latency measurement, unbounded Monte Carlo input, synchronous Monte
   Carlo throttling the feed, a full-table repaint on every event, a
   cross-thread `call_from_thread` failure silently swallowed into
   `EventBus.failures`, and a repaint-timer teardown race — plus two more
   found by reading rendered output rather than metrics. The repaint-rate
   fix is **ADR-0014**: screen redraws capped at a fixed 15 Hz, decoupled
   from event arrival rate, while `TerminalState` still applies every
   event synchronously with no timer in that path.
5. **ADR-0015**: `LiveTradingLoop` folds its own approved orders into the
   exposure `FixtureCorrelationLimit` reasons about automatically, closing
   a real correctness gap — nothing but the terminal demo's own hand-wired
   subscriber ever called `update_positions` before this, so cumulative
   same-fixture exposure was never actually capped for any other caller.
   `update_positions` remains available as a seed/override; the loop's own
   approvals now compose additively on top of it rather than requiring an
   external round trip through every caller.
6. This documentation commit.

**The dashboard is in scope for this milestone.** `docs/HANDOFF_M14.md`'s
own Open Question 2 asked whether commit 4 belongs to M14's numbering,
since this section's original paragraph never mentioned a UI. It does:
ADR-0013 is exactly the "operator-facing terminal" ADR-0012 anticipated as
this milestone's live loop needing a consumer an operator can actually
watch, built at explicit user request against the loop this milestone
shipped, and every commit above depends only on what M1-M13 already built
plus this milestone's own commits 1-3 — no scope from M15 or later pulled
forward.

**Realized P&L and Closing Line Value are still not shown as numbers.**
Nothing settles a live paper bet yet (`pricing.settlement` needs a final
outcome this loop never produces) and CLV tracking (M11 commit 3) is not
wired into the live loop. Both remain honestly labelled unavailable in the
dashboard rather than fabricated — ADR-0013's own rule, unchanged by this
milestone's completion.

`make check` clean after each commit; 1514 passed, 3 skipped, 98% overall
coverage. `terminal/state.py` and `terminal/app.py` at 99%,
`pipelines/live_loop.py` at 99%.

### M15 — Monitoring, Drift Detection, CI/CD Hardening *(complete)*

Data freshness monitoring, model performance drift over time, and
production-grade CI/CD (deployment, not just test/lint/build).

**Delivered as five commits:**

1. `monitoring/ports.py`: interfaces before backend, the same staging
   M2's `data/storage/ports.py` and M13's `experiment/ports.py`/
   `registry/ports.py` went through. `FreshnessReport` (a dataset's
   staleness, `is_stale` computed from `age`/`max_age`) and `DriftReport`
   (a metric's distance from its training-time baseline, `evaluated_at`-
   anchored so a series of them is genuinely "drift *over time*"), plus
   `MetricsSink` — `ARCHITECTURE.md` §10's own promised seam ("the
   interface for emitting metrics is kept generic") finally given a
   shape, with `LoggingMetricsSink` as the one implementation for now
   (structured logging, matching ADR-0006's env-var-only `SecretsProvider`
   precedent for "one real implementation, not a placeholder").
2. `monitoring/freshness.py`: `check_freshness`/`check_all`, reading
   `data.storage.ports.DatasetVersionRepository.latest()` deliberately —
   that method's own docstring already scopes it to live pipelines, not
   point-in-time reproduction, and this module says so explicitly rather
   than quietly departing from the point-in-time discipline elsewhere in
   this codebase. Staleness and "never registered" are reportable
   findings, never errors; a registered snapshot dated after the check
   instant (clock skew) is the one thing that raises.
3. `monitoring/drift.py`: `detect_drift_all`/`drift_against_baseline`,
   composing a caller-supplied real evaluation
   (`models.evaluation.evaluate_match_winner_source`) against a promoted
   run's recorded baseline (`experiment.ports.ExperimentTracker`) — no
   generic model-loading mechanism added, since `registry
   .ModelRegistryEntry.artifact_uri` deliberately stays an opaque,
   never-opened pointer per M13's own decision. Reports *model-performance*
   drift (Brier score, log loss, RPS) specifically; see "Not provided"
   below for what this deliberately excludes.
4. `.github/workflows/ci-cd.yml`: the CI list `ARCHITECTURE.md` §10 has
   documented since Milestone 1 (ruff, black, mypy, pytest, Docker image
   build) but that no `.github/` ever existed to run, plus the deployment
   half this milestone's own wording adds — GHCR image publishing,
   confirmed with the user as the one target reachable with zero new
   credentials. Every third-party action pinned to a full commit SHA
   resolved live via `gh api`, not guessed; least-privilege permissions;
   a fork pull request cannot publish (the login step is skipped by its
   own `if`, not merely told not to push). `tests/unit/ci/test_workflow_config.py`
   pins the properties a silent future edit could regress.
5. This documentation commit.

**What M15 provides.** Three composable, fully-tested library checks
(`monitoring.freshness.check_all`, `monitoring.drift.drift_against_baseline`,
and the `MetricsSink` seam) ready for an operator or a future scheduler to
call; and a real, working CI/CD pipeline that lints, formats, type-checks,
tests (against a real Postgres service, so the `integration`-marked
suites actually run rather than self-skip), builds the production Docker
image on every trigger, and publishes it to GHCR on `main`/version tags.

**What M15 does not provide, and why each is a real gap rather than an
oversight:**

- **No scheduler, CLI entrypoint, or dashboard wiring calls these checks
  automatically.** `monitoring.freshness`/`monitoring.drift` are library
  functions today, the same "capability proven by its test suite, no CLI
  required for completion" precedent M3/M4/M6/M7 already set — nothing
  in `src/` outside `monitoring/` itself imports them yet
  (`config.settings.MonitoringSettings` is the only other consumer, and
  it only carries thresholds, not a caller). Wiring one into, say, the
  terminal dashboard's System Health panel or a cron-style job is real
  future work.
- **No historical persistence of a `FreshnessReport`/`DriftReport`.**
  Every check is computed fresh and returned in-memory; nothing stores a
  report for later trend analysis. "Drift over time" today means "compare
  against the training-time baseline at the instant you ask," not "chart
  every past check."
- **Model-performance drift only — not data/feature drift.** This
  module reports calibration-metric movement (Brier score, log loss,
  RPS); it says nothing about whether a model's *input* distribution has
  shifted (population stability, covariate drift). Nothing in this
  codebase computes a feature-distribution statistic, and ROADMAP's own
  wording ("model performance drift") does not ask this milestone to.
- **GHCR image publishing is not a running production service.** The CD
  job publishes a Docker image artifact to a registry — that is the
  entire scope of "deployment" this milestone implements. Nothing pulls,
  runs, or exposes that image anywhere: there is no deployment target
  (no Kubernetes manifest, no systemd unit, no cloud host, no ingress),
  matching the Dockerfile's own `prod` stage, whose `CMD` is still a
  smoke test ("Milestone 1 has no pipeline entry points yet ... no real
  'run the app' command to default to honestly"). Publishing an image is
  a necessary precondition for a later real deployment, not the
  deployment itself.
- **The workflow has not yet executed on GitHub's own runners as of this
  commit.** Validated as far as is possible without that: `actionlint`
  (zero findings) against the real GitHub Actions schema, YAML parses
  cleanly, every pinned action SHA verified live against `gh api`. The
  first real proof of the workflow itself is the push that lands it on
  `main`.
- **Every M14 limitation still stands, unchanged by this milestone** —
  realized P&L, CLV, and fixture kickoff/score remain unavailable in the
  dashboard; `TerminalState._orders` is still unbounded; the M14
  handoff's own Open Question 3 (no real `ModelRegistry`/
  `ExperimentTracker`/`StreamingDataProvider` has been exercised against
  the dashboard together) is unchanged by anything in M15.

`make check` clean after each commit; 1594 passed, 4 skipped, 98% overall
coverage. `monitoring/ports.py`, `monitoring/freshness.py`,
`monitoring/drift.py`, `monitoring/sinks.py`, and
`tests/unit/ci/test_workflow_config.py` all 100%.

This is the last milestone `docs/ROADMAP.md` currently names. Future work
is whatever "what M15 does not provide" above surfaces as worth doing
next, not a pre-numbered M16 — none of it was scoped or decided during
this milestone.

## Explicitly out of scope until their milestone

No betting models, data ingestion, or ML implementation before their
designated milestone. M2 delivers vocabulary and interfaces only.

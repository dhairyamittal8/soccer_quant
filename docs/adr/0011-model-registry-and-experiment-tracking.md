# ADR-0011 — Model registry and experiment tracking: two Protocols, interfaces before backend

- Status: Accepted
- Date: 2026-08-06
- Deciders: rohil@ercindia.com
- Related: ADR-0005 (storage split), ADR-0010 (canonical Prediction)

## Context

M6-M10 shipped five real models (Poisson, Dixon-Coles, Elo, the Bayesian
hierarchical Poisson, LightGBM, and the ensemble stacker), each identified in
`core.predictions.Prediction.model_version` by a free-text string a caller
picks by hand (`models/evaluation.py`'s `name` parameter). Nothing records
*what produced* a given `model_version` — its training config, random seed,
or the exact Gold snapshot it trained on. `docs/ARCHITECTURE.md` §8.8 requires
exactly that: "every model artifact records its exact data version, config,
and random seed. A model run that cannot be exactly reproduced from its
registry entry is treated as a bug." §8.7 scoped `registry/` and `experiment/`
as interfaces-first, concrete backend deferred to "the milestone where the
first real model is trained" — that milestone has now passed, five times
over, so M13 is that deferred work.

## Decision

### Two Protocols, not one

`experiment.ExperimentTracker` records every training attempt as an
`ExperimentRun` — including ones nobody would ship. `registry.ModelRegistry`
records only the subset promoted to a real `model_version` a `Prediction` can
carry, as a `ModelRegistryEntry` that references the `ExperimentRun` which
produced it by `experiment_run_id` rather than duplicating its fields. Most
training attempts (a hyperparameter sweep's losing trials, a run that
crashed) are never promoted; collapsing the two into one type would force a
choice between recording only promoted models (losing sweep visibility) or
treating every attempt as production-eligible (making "which model is this
Prediction using" a query over noise).

Duplicating `dataset_version_id`/`config`/`random_seed` onto the registry
entry as well as the experiment run was considered and rejected: a registry
entry that disagreed with its own experiment run about its seed or config
would be exactly the "two things claim one identity" corruption
`DatasetVersionRepository.register`'s `ImmutabilityError` already exists to
prevent elsewhere in this codebase. One source, referenced, not copied.

### Reproducibility fields, mirrored from `DatasetVersion`

Both `ExperimentRun` and `ModelRegistryEntry` are frozen pydantic models,
following `data.storage.ports.DatasetVersion`'s own shape:

- `ExperimentRun` carries `dataset_version_id` (FK to
  `DatasetVersionRepository`'s own `version_id` — the exact Gold snapshot
  trained on), `feature_set_version` (matches `Prediction.feature_set_version`
  exactly), `config: Mapping[str, ConfigValue]` (the flat hyperparameter
  mapping every `fit()` already accepts positionally — `num_leaves`,
  `learning_rate`, etc. for LightGBM; PyMC's sampler settings for the
  Bayesian model), and `random_seed: int | None` (mirroring
  `bayesian.fit`'s existing `random_seed: int | None = None` and
  `gbm.fit`'s existing `seed: int = 42` — nullable because not every fit is
  stochastic).
- `ModelRegistryEntry` carries `model_version` (the exact string
  `Prediction.model_version` and `models/evaluation.py`'s `name` already use
  — the registry's job is to make that string a checkable identity rather
  than an unenforced convention) and `artifact_uri: str`, an opaque pointer
  to wherever the trained object itself lives. This ADR does not open,
  validate, or choose a scheme for that URI — no artifact blob store is
  built here (see Non-goals).

### Immutable, append-only registration

`ExperimentTracker.record()` and `ModelRegistry.register()` both raise
`ImmutabilityError` on a re-submission under an existing ID whose contents
differ, and silently accept an identical re-submission — the same contract
`DatasetVersionRepository.register` already implements for exactly the same
reason (§2's append-only rule; a `model_version` that could point at
different weights while claiming to be unchanged breaks every downstream
reproducibility claim).

### Interfaces before backend, again

This commit adds `experiment/ports.py` and `registry/ports.py` — Protocols
and value objects only, no Postgres. The backend lands in a following M13
commit. This is the same staging ADR-0005's own storage split went through:
`data/storage/ports.py`'s repository Protocols were defined in M2
(`6a666ac`), and the concrete DuckDB/Parquet/Postgres backends did not land
until M7 (`3dab6d5`) — training and evaluation code can be written and
tested against a stable contract well before a database exists to back it.

### Non-goals (this ADR only)

- **No artifact blob storage.** `artifact_uri` is opaque; where a serialized
  model actually lives (local pickle, object storage, an MLflow-style
  server) is not decided here. Building that ahead of a concrete consumer
  is exactly the premature infrastructure §8.7 warns against — M14 is the
  first real consumer (loading a registered model to serve live pricing),
  and is where that choice belongs.
- **No "current production model" concept.** `ModelRegistry.latest()`
  returns the most recently *registered* entry for a family, explicitly not
  a promotion/rollback mechanism — the same caveat
  `DatasetVersionRepository.latest()` already carries ("not for backtests or
  training runs... resolves at execution time"). If M14 needs "the model
  currently serving live pricing" to be a different thing than "the most
  recently trained one," that is its own decision, made against evidence of
  what M14 actually needs.
- **No wiring into `models/evaluation.py` or the `fit()` functions
  themselves.** This commit is the interface; a later M13 commit connects
  real training runs to it.

## Consequences

- `registry/` and `experiment/` stop being empty scaffolding
  (`__all__: list[str] = []`) and gain a real, testable contract.
- Existing code (`models/evaluation.py`'s manual `model_version` strings,
  every `fit()` call in tests) is untouched — nothing currently constructs
  an `ExperimentRun` or a `ModelRegistryEntry`, so nothing breaks.
- Per ADR-0005, the eventual concrete implementation is Postgres — small,
  relational, and where §8.7 already said a lightweight backend is
  acceptable before reaching for heavier infrastructure (MLflow, W&B).
  Unit tests exercise the Protocol contract against an in-memory fake; the
  Postgres-backed implementation, once it lands, is tested against a real
  Postgres, per ADR-0005's existing rule against SQLite (or any other)
  stand-in for that proof.

## Revisit when

M14 needs to resolve "the model currently serving live pricing" as
something other than `ModelRegistry.latest()` — a promotion/rollback
concept most likely, sized against what M14's paper-trading loop actually
requires rather than guessed at now.

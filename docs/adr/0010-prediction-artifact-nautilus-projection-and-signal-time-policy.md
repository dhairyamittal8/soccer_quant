# ADR-0010 — Canonical predictions, Nautilus projection, and signal-time odds policy

- Status: Accepted
- Date: 2026-08-03
- Deciders: rohil@ercindia.com
- Related: ADR-0002 (Nautilus integration boundary), ADR-0007 (Gold is canonical)

## Context

Milestone 5 introduces NautilusTrader and the first backtest path. ADR-0002
deliberately left the fixture-market-selection to Nautilus instrument mapping
open until the data and feature layers existed. Those layers now exist, as does
the M5 Elo feature set, so M5 needs a stable artifact at the boundary between
prediction and execution.

The current historical odds provider supplies one observation at kickoff for
each fixture. That shape is adequate for canonical odds ingestion, but it does
not prove a price was available before an arbitrary prediction time. A
backtest must not silently treat that observation as pre-match executable.

## Decision

### Canonical Prediction

`core.predictions.Prediction` is the canonical, engine-independent output of a
model. It contains:

- `fixture_id`
- `market`
- `selection`
- `model_version`
- `prediction_timestamp`
- `predicted_probability`
- `fair_odds`
- `confidence`
- `feature_set` and `feature_set_version`

The `market` and `selection` fields use the existing canonical `Runner`
taxonomy: a runner is already the type-safe pairing of a market with a valid
selection. `fair_odds` is derived from `predicted_probability` on construction,
so the two cannot disagree. Predictions are frozen value objects and have no
Nautilus dependency.

This is the only artifact exported from prediction code to execution engines.
Models produce Predictions; pricing, staking, and risk may consume them in
their own milestones, but prediction generation does not create engine
instruments, orders, or catalog records.

### Nautilus projection

All mapping from `Prediction` into NautilusTrader concepts belongs exclusively
to `integrations/nautilus/`, as ADR-0002 requires. The integration projects a
Prediction into an adapter-owned projection carrying:

- a deterministic Nautilus instrument identifier derived from fixture ID and
  runner identity,
- the prediction timestamp,
- the predicted probability and fair odds, and
- the pinned model and Feature Store versions.

The projection is a build artifact of canonical Gold/features/predictions. It
is never a source of truth and never read by non-Nautilus consumers, per
ADR-0007. No module outside `integrations/nautilus/` may import
`nautilus_trader`; an AST-based import guard enforces this in CI.

M5's v1 catalog projection supports Match Winner (1X2) predictions only. This
matches M5's market scope; the canonical `Prediction` remains capable of
representing every existing Runner for later pricing milestones.

### Signal-time odds policy

For each Prediction, Backtest v1 selects the latest canonical `OddsQuote` for
the same fixture and runner whose `observed_at` is **strictly before**
`prediction_timestamp` and whose `ingested_at` is at or before that timestamp.
No quote observed at or after the prediction may be used.

The football-data.co.uk source currently stores one closing/kickoff
observation. It may therefore produce no eligible quote for a pre-kickoff
prediction. Backtest v1 records this as an unavailable signal-time price and
excludes that prediction from price-dependent evaluation; it never falls back
to the kickoff quote. The selector is intentionally a time-series query so it
works unchanged when a provider supplies earlier quote snapshots.

Probability-only calibration metrics can still evaluate completed predictions
against outcomes without an executable price. Any return, edge, staking, or
execution metric remains out of scope until a signal-time quote is available.

## Consequences

- Prediction code stays engine-independent and unit-testable without
  NautilusTrader.
- A future execution-engine replacement rewrites one integration package; it
  does not change model output, Gold, or Feature Store definitions.
- Backtests fail closed for unavailable historical prices instead of
  manufacturing executable signal-time odds from kickoff snapshots.
- The first M5 catalog projection is deliberately narrow (1X2) while retaining
  a generic canonical prediction shape for later markets.

## Revisit when

A live odds provider introduces exchange order-book semantics that require
representing separate executable back and lay instructions, or a prediction
consumer needs an artifact beyond one fixture-market-selection probability.

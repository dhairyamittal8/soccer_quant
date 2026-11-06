# Architecture Decision Records

Each ADR records one decision that shaped the system, the context that forced
it, and the consequences we accepted. ADRs are immutable once accepted: a
decision that turns out to be wrong is superseded by a new ADR, not edited in
place, so the reasoning that looked right at the time stays legible later.

Per `docs/ARCHITECTURE.md` §1, any deviation from the architecture discovered
while implementing a milestone must be captured here *before* the code merges.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-monorepo.md) | Monorepo over polyrepo | Accepted |
| [0002](0002-nautilus-integration-boundary.md) | NautilusTrader as execution and backtesting engine, behind a one-way integration boundary | Accepted |
| [0003](0003-initial-market-scope.md) | Initial betting market scope and ordering | Accepted |
| [0004](0004-staking-policy.md) | Fractional Kelly (25%) as the default staking policy | Accepted |
| [0005](0005-storage-split.md) | DuckDB + Parquet for analytics, PostgreSQL for metadata, no SQLite | Accepted |
| [0006](0006-secrets-interface.md) | Pluggable secrets interface, environment variables for local development | Accepted |
| [0007](0007-gold-is-canonical.md) | Gold is the canonical dataset; Nautilus data types are a derived projection | Accepted |
| [0008](0008-single-dataset-parameterised-provider-port.md) | One dataset-parameterised provider port, not one Protocol per domain | Accepted |
| [0009](0009-feature-store-scope-and-gold-storage.md) | Feature store scoped per definition; Gold partitioned by feature set; lineage by query | Accepted |
| [0010](0010-prediction-artifact-nautilus-projection-and-signal-time-policy.md) | Canonical predictions, Nautilus projection, and signal-time odds policy | Accepted |
| [0011](0011-model-registry-and-experiment-tracking.md) | Model registry and experiment tracking: two Protocols, interfaces before backend | Accepted |
| [0012](0012-streaming-event-architecture.md) | A push event stream alongside the pull provider port, and one in-process bus | Accepted |
| [0013](0013-in-process-terminal-dashboard.md) | An in-process terminal dashboard, not a browser UI, for M14 | Accepted |
| [0014](0014-dashboard-repaint-rate-cap.md) | Cap dashboard repaints to a fixed rate, decoupled from event rate | Accepted |
| [0016](0016-third-party-betting-libraries.md) | Third-party betting libraries (WagerBrain, sports-betting, NautilusTrader) and ArbForge deviations | Accepted |
| [0017](0017-arbforge-trust-gate-and-model-stack.md) | ArbForge trust gate, market-anchored models, and credit planning | Accepted |

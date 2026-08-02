# ADR-0005 — DuckDB + Parquet for analytics, PostgreSQL for metadata, no SQLite

- Status: Accepted
- Date: 2026-08-02
- Deciders: rohil@ercindia.com

## Context

The platform has two storage workloads with genuinely different shapes, and
trying to serve both from one engine compromises both:

- **Analytical / bulk.** Match history, odds time series, feature tables.
  Wide, append-heavy, scanned in columnar fashion, rebuilt from Bronze when a
  transformation changes. Low tens of millions of rows at full scope — large
  enough that row-oriented scans hurt, small enough that a distributed engine
  is pure overhead.
- **Transactional / operational.** Crosswalk, dataset and model registries,
  experiment runs, orders, fills, positions, the bankroll ledger, risk limits
  and breaches, config audit. Small, relational, concurrently written,
  capital-affecting, and requiring real ACID guarantees and foreign keys.

## Decision

**DuckDB over Parquet** for research datasets, the medallion zones
(bronze/silver/gold), and feature storage.

**PostgreSQL** for metadata, experiment tracking, configuration audit, and all
operational/capital-affecting records.

**SQLite is not used anywhere in this system** — not as a production store,
not as a "lighter local alternative" to Postgres, and not as a test double for
it.

Where the two stores could disagree about anything money-related, **Postgres
is the system of record.**

### Why not SQLite

The tempting use is "Postgres is heavy for local dev, run SQLite instead."
That trade is worse than it looks:

- It creates two schema dialects to maintain, and guarantees that the one
  developers exercise daily is not the one that runs in production. Every
  Postgres-specific feature the metadata layer wants — `JSONB`, proper
  `timestamptz` semantics, real concurrent writers, richer constraints —
  either gets avoided to preserve portability, or gets used and silently
  breaks the local path.
- Divergence between the development and production database is a classic
  source of bugs that only appear in production, in a component whose bugs
  cost money directly.
- The premise is false anyway: `docker-compose up` already provides a real
  Postgres locally, and has since Milestone 1.

For the analytical workload SQLite is simply the wrong tool — row-oriented
storage against columnar scan patterns, where DuckDB is purpose-built and
equally zero-infrastructure.

### Why DuckDB + Parquet rather than a warehouse or a lakehouse format

Parquet is the storage format across all three medallion zones: columnar,
portable, compressible, and directly queryable without a server process.
DuckDB runs in-process over it with no infrastructure to operate.

Delta Lake or Iceberg would add ACID and time-travel over the lake, but the
properties they provide are ones we already get more cheaply: immutability by
append-only convention, and versioning by explicit dataset snapshots recorded
in Postgres. At this data volume their operational cost is not repaid.

## Consequences

- Any component needing transactional guarantees requires Postgres to be
  running. This is accepted, and it is why compose ships one.
- Tests must not reach for SQLite as a convenient stand-in. Repository
  *interfaces* are tested against in-memory fakes; the Postgres-backed
  implementations are tested against a real Postgres. This is a deliberate
  cost: an in-memory fake proves the interface contract, and only a real
  engine proves the SQL.
- Bulk data never enters Postgres. Odds and match-level volume live in
  Parquet, with Postgres holding references and manifests. A pull request that
  starts inserting per-match rows into Postgres is violating this ADR, not
  extending it.
- The Parquet lake is accessed through a storage interface, so today's local
  filesystem backend can become S3/GCS without touching callers. The cloud
  backend is not built now.

## Milestone note

Milestone 2 defines repository *interfaces* and in-memory implementations
only. No DuckDB, Parquet, or Postgres driver dependency is added there — the
concrete backends land in the milestone that first needs to persist real data.

## Revisit when

Paid tick-level odds providers push volume up by orders of magnitude (revisit
the analytical store, most likely toward a time-series engine — the `OddsQuote`
schema was deliberately designed to make that swap additive), or a genuine
multi-writer/high-availability requirement appears for the operational store.

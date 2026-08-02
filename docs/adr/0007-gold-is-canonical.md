# ADR-0007 — Gold is the canonical dataset; Nautilus data types are a derived projection

- Status: Accepted
- Date: 2026-08-02
- Deciders: rohil@ercindia.com
- Related: ADR-0002 (Nautilus integration boundary)

## Context

ADR-0002 adopts NautilusTrader as the execution and backtesting engine.
Nautilus consumes data through its own types — `Instrument`, `Data` subclasses,
a `ParquetDataCatalog` with its own on-disk layout and schema conventions.

There is an obvious shortcut available: write the ingestion pipeline so it
produces Nautilus types directly, and treat the `ParquetDataCatalog` as the
platform's dataset. It removes a translation step and a duplicate copy of the
data.

It also quietly makes a third-party trading framework the definition of what a
football match *is* in this system. The earlier design in
`PLATFORM_ENGINEERING_DESIGN.md` §3 listed the Nautilus `ParquetDataCatalog`
as one of the platform's stores, which reads as a step toward exactly that.

## Decision

**The canonical Gold dataset is provider-agnostic, engine-agnostic, and stored
independently of Nautilus.** It is defined by our canonical schemas
(`data/schemas/`), stored as Parquet under our own medallion layout, versioned
by our own dataset registry, and queried by DuckDB.

**Nautilus-compatible data is produced by an adapter, on demand, from Gold.**
It is a *derived projection* — a build artifact of the integration layer, not a
store in its own right. It is reproducible from Gold at any time, and it is
never the thing anything else reads from.

**Nautilus is never the canonical data model.** No canonical schema in
`data/schemas/` may be defined in terms of, or constrained by, a Nautilus type.

Consequences for the earlier design: the `ParquetDataCatalog` row is removed
from the platform's store table and re-described as a derived artifact owned by
`integrations/nautilus/`.

Data flow:

```
providers → bronze → silver → crosswalk → GOLD (canonical, versioned)
                                            │
                          ┌─────────────────┼──────────────────┐
                          ▼                 ▼                  ▼
                   feature store      research / DuckDB   integrations/nautilus
                    (training)         (ad hoc analysis)   → Nautilus catalog
                                                             (derived, rebuildable)
```

Every arrow points *away* from Gold. None point back into it.

## Alternatives considered

**Make the Nautilus catalog the canonical store.** Rejected. It couples the
meaning of our data to a vendor's release cycle, forces non-backtest consumers
(training, research, calibration analysis, reporting) to depend on a trading
framework to read a football match, and makes a future engine change a data
migration rather than an adapter rewrite. It optimises for the one consumer
that has an adapter available at the cost of every consumer that does not.

**Maintain both as peers, synchronised.** Rejected outright — two writable
copies of the same data with no designated winner is a reconciliation problem
with no correct answer, and the failure is silent divergence.

## Consequences

**Gained**

- Gold outlives any engine decision. Replacing Nautilus costs one adapter.
- Non-backtest consumers — training, calibration analysis, ad hoc research,
  reporting — read Gold directly with DuckDB and never import a trading
  framework to answer a question about football.
- Point-in-time correctness, lineage, and dataset versioning stay enforced in
  one place, on our own schema, rather than being partly delegated to a
  vendor's catalog semantics.

**Cost, accepted**

- A translation step, and a second physical copy of the subset Nautilus needs.
  At this data volume the storage cost is negligible; the CPU cost is a
  rebuild step in the backtest pipeline.
- The projection can go stale relative to Gold. Mitigation: the projection
  records the exact `dataset_version` it was built from, and a backtest that
  requests a version the catalog was not built from rebuilds it rather than
  silently running against whatever happens to be on disk. A backtest running
  against an unpinned or mismatched dataset version is a correctness failure,
  not a performance concern.

## Revisit when

Never, in the sense that matters: the canonical model belongs to us. What may
change is the *shape* of the projection as Nautilus's data model evolves, which
is an adapter concern by construction.

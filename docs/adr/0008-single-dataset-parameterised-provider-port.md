# ADR-0008 — One dataset-parameterised provider port, not one Protocol per domain

- Status: Accepted
- Date: 2026-08-02
- Deciders: rohil@ercindia.com
- Supersedes: `ARCHITECTURE.md` §5.2 as written in v1

## Context

The two design documents specified the provider boundary two incompatible
ways, and the conflict surfaced during the pre-Milestone-2 consistency review
— before any code was written against either.

- `ARCHITECTURE.md` §5.2 (v1) called for **one `Protocol` per data domain**:
  `MatchResultsProvider`, `OddsProvider`, `XgProvider`, `InjuryProvider`,
  `WeatherProvider`, `RefereeStatsProvider`, `TransferProvider`,
  `SentimentProvider`.
- `DATA_LAYER_DESIGN.md` §3 called for **one `DataProvider` Protocol**
  parameterised by a `DatasetType` enum, with `fetch_raw`/`parse` as the only
  two methods an adapter implements and retry/caching/rate-limiting applied
  around it by composition.

Milestone 2 delivers the provider interfaces. It cannot deliver both.

## Decision

Adopt the **single dataset-parameterised `DataProvider` port** from
`DATA_LAYER_DESIGN.md` §3. The per-domain Protocol list in `ARCHITECTURE.md`
§5.2 is superseded; those names survive as `DatasetType` members, not as
separate interfaces.

## Rationale

Three arguments, in descending order of force:

1. **The per-domain Protocols had no consumer.** Their stated purpose was to
   describe "what the domain layer needs." But the domain layer never calls a
   provider. Models, pricing, and risk read Gold and the feature store, via
   repositories. Providers are called only by ingestion. An interface designed
   for the needs of a caller that does not exist is speculative by
   construction — precisely the failure mode `ARCHITECTURE.md` §8.2 warns
   about, applied to our own abstraction rather than a vendor's.

2. **Real providers are multi-domain, so per-domain Protocols fragment one
   adapter into several.** football-data.co.uk serves fixtures *and* odds;
   FBref serves team *and* player statistics. Under per-domain Protocols, one
   vendor becomes several classes that must share authentication, a session, a
   rate-limit budget, and a cache — shared state split across classes that the
   type system then insists are unrelated. Under one port with a
   `supported_datasets` list, a provider is one object that declares what it
   serves.

3. **Cross-cutting policy attaches to (provider, dataset), not to domain.**
   Rate limits, cache TTLs, and update patterns vary per dataset *within* a
   provider. `DATA_LAYER_DESIGN.md` §3's design — `rate_limit_policy(dataset)`,
   `cache_policy(dataset)`, `update_pattern(dataset)` — expresses that
   directly, and lets the base adapter apply retry/rate-limit/cache uniformly
   by composition. Per-domain Protocols would have each domain's adapter
   re-implement the same wrapper.

The counter-argument is real and worth stating: a single port is less
type-precise. `fetch(DatasetType.FIXTURES, ...)` cannot be checked at compile
time to return fixtures the way a `MatchResultsProvider.get_results()` could.
We accept that, because the type safety that actually matters is at the
*output* boundary — every record is validated against its canonical schema
before it reaches Silver (§5.3, and the Milestone 2 validation layer). A
provider returning the wrong shape is caught there, with a quarantine record
and a reason code, rather than by a signature that only constrains adapters we
wrote correctly anyway.

## Consequences

- Milestone 2 defines one `DataProvider` Protocol, the `DatasetType` and
  `UpdatePattern` enums, the `RawBatch` envelope, and the policy return types.
  It defines no per-domain Protocols and no adapters.
- `ARCHITECTURE.md` §5.2 is rewritten to match; the domain names it listed
  become `DatasetType` members.
- Dataset coverage stays a per-provider declaration (`supported_datasets`),
  so asking "who can serve xG" is a runtime query over the provider registry,
  not a static type question. This is what the provider-precedence config
  (`DATA_LAYER_DESIGN.md` §7) already assumed.
- The output-side guarantee carries more weight now, which is a reason to
  treat the validation layer as load-bearing rather than defensive
  boilerplate.

## Revisit when

A consumer appears that genuinely needs a narrow, statically-typed,
single-domain view of a provider. Note that "ingestion would be tidier" is not
that: ingestion is dataset-driven by design.

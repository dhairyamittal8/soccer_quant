# ADR-0009 — Feature store scoped per definition; Gold partitioned by feature set; lineage by query

- Status: Accepted
- Date: 2026-08-03
- Deciders: rohil@ercindia.com

## Context

`ARCHITECTURE.md` §5.6 states the feature store's retrieval contract only
conceptually: `get_features(entity_ids, as_of: datetime) -> FeatureFrame`.
It does not say whether one `FeatureStore` spans every registered feature
definition or serves one definition at a time, and §5.5 specifies Bronze's
partition scheme (`provider/domain/date`) and Silver's (`competition/season`)
explicitly but is silent on Gold's. Milestone 4 had to resolve both to
implement anything, and a third question came with them: `DatasetVersion
.source_content_hashes` (§5.5's lineage field, defined in Milestone 2) has
no established way to populate itself, since `CanonicalRecord` retains no
link back to the Bronze payload it was derived from — only a *quarantined*
candidate does (`QuarantinedRecord.source_content_hash`).

## Decision

**One `FeatureStore` instance serves one `(feature_set, feature_set_version)`.**
`FeatureFrame` already carries `feature_set`/`feature_set_version` as
whole-frame fields, not per-row — a single frame is one definition's output —
so the natural unit of "a queryable store" is the same definition, not a
store spanning every one ever registered. A caller wanting several feature
sets holds several store instances.

**Gold is partitioned by `feature_set/feature_set_version`.** This extends
Bronze's and Silver's own partitioning logic (ADR-0005) to Gold's shape:
each store instance owns one directory, and `write_frame` appends one
Parquet file per published snapshot within it — the same append-only
pattern Bronze uses for batches and Silver for record versions.

**Lineage is a query over Bronze, not a stored per-row link.** Given a
Gold snapshot was built from `(provider_id, dataset)` pairs, its
`source_content_hashes` are derived by asking `BronzeRepository
.iter_batches` what it currently holds for those pairs, rather than by
each `CanonicalRecord` carrying its originating Bronze `content_hash`
forward through Silver.

## Rationale

**Per-definition stores keep `get_features` cheap to implement correctly.**
A store spanning every registered definition would have to merge frames
of different shapes (different `feature_names`, potentially different
`entity_type`s) into one response, which `FeatureFrame`'s current shape
cannot represent without becoming a wide, sparse, multi-definition table —
a real design with real costs that no consumer has asked for yet. Per
`ARCHITECTURE.md` §8.2, that is exactly the kind of interface not to build
ahead of a validated need.

**Query-based lineage costs no schema change against a real gap.** Adding
a `source_content_hash` field to `CanonicalRecord` would touch Milestone
2's envelope — used by every canonical schema — for a milestone-4 need,
and `ARCHITECTURE.md` §2's immutability rule means that field could not
later be backfilled onto records already ingested without them silently
losing the very audit trail it exists to provide. The accepted cost is
precision: `collect_lineage` records what Bronze currently holds for a
(provider, dataset) pair, not which exact rows a specific Gold row was
computed from. That is coarser than a row-level link, but it answers the
question ADR-0005's own audit-trail rationale actually cares about — which
vendor responses a snapshot could have been built from — and remains
available to tighten later if a row-level need appears.

## Consequences

- A caller needing multiple feature sets' values for the same entities
  composes multiple `get_features` calls (one per store) itself; nothing in
  Milestone 4 merges them. This is deferred work, not a closed decision —
  revisit if a model-training consumer needs one wide frame across several
  definitions.
- Gold's partition path (`{feature_set}/{feature_set_version}/`) is now a
  precedent later feature sets are expected to follow, the same way new
  providers already follow Bronze's.
- `DatasetVersion.source_content_hashes` published by `publish_snapshot`
  answers "which vendor payloads could have contributed," not "which rows
  did." A lineage investigation that needs the latter still has to fall back
  to Bronze/Silver's own `ingested_at` and provider attribution.

## Milestone note

Milestone 4 delivers the feature store's *infrastructure* — retrieval
contract, point-in-time access, snapshot/version publishing, the
definition registry, and the DuckDB+Parquet Gold backend — proven
end-to-end with one trivial, test-only transform. It does **not** deliver
`docs/ROADMAP.md`'s M4 "initial feature set" (recent form, rest days,
home/away splits): those are real football feature transforms, out of
scope for infrastructure work, and are called out as still owed before
M5's Elo/Poisson baselines can consume them.

## Revisit when

A consumer needs `get_features` to return more than one feature
definition's columns in one call, or a lineage investigation needs a
row-level link tighter than "which payloads this snapshot's provider/
dataset pairs currently hold" — whichever comes first.

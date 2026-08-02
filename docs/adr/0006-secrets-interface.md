# ADR-0006 — Pluggable secrets interface, environment variables for local development

- Status: Accepted
- Date: 2026-08-02
- Deciders: rohil@ercindia.com

## Context

The platform will hold three classes of credential, with sharply different
blast radii:

1. Data-provider API keys — leaking one costs money and access.
2. Database credentials — leaking one exposes the bankroll ledger and every
   position.
3. Exchange trading credentials — leaking one loses capital directly, and
   confusing the paper set with the live set places real bets by accident.

Standing up Vault or a cloud secrets manager for a single-developer platform
that has not yet ingested its first row is premature infrastructure. Hardcoding
`os.environ` lookups throughout the codebase is the failure it degenerates
into: by the time a real secrets backend is warranted, the call sites are
scattered through every adapter, and adding one becomes a refactor of
everything that ever needed a credential.

## Decision

**Local development uses environment variables, loaded from a gitignored
`.env`.** This is already in place from Milestone 1: `pydantic-settings` reads
`.env`, secrets are typed `SecretStr` so they cannot leak into a repr or a log
line, and `.env.example` documents every required name without holding a
single real value.

**All credential access goes through a `SecretsProvider` interface**, with the
environment-variable implementation as the first (and, for now, only)
implementation. Vault, AWS Secrets Manager, or GCP Secret Manager are added
later as additional implementations, with no change at any call site.

Three rules bind every implementation:

1. **Configuration references a secret by name, never by value.** A resolved
   config object may carry `odds_api_key_ref: "odds_api_key"`; it must never
   carry the key itself, because the resolved config is *recorded* with every
   run for lineage and reproducibility. A secret in a config snapshot is a
   secret in permanent storage.
2. **Least privilege, hard-separated by class.** Ingestion credentials and
   trading credentials are distinct credential sets. Compromising one must not
   expose the other.
3. **Paper and live exchange credentials are different accounts entirely** —
   never one credential selected by a config flag. A config bug must not be
   able to turn a paper run into a live one; that failure mode is prevented by
   making the live credential *absent* from a paper environment, not by making
   it conditionally unused.

## Alternatives considered

**Vault from day one.** Rejected as premature infrastructure — real
operational cost (deployment, unsealing, availability, backup) against a
single-developer platform with no live capital and no production deployment.
The interface preserves the option at near-zero cost.

**Direct `os.environ` access at each call site.** Rejected. It is the same
amount of work today and forecloses migration; there is no point at which the
interface becomes cheaper to introduce than it is now.

## Consequences

- One indirection between a caller and its credential. Cheap, and it is what
  makes the backend swappable.
- The secrets interface is the natural place to hang the access audit trail
  (which process pulled which secret, when) — a requirement that would
  otherwise have no single point to attach to.
- Migration to a real backend becomes a new implementation plus a config
  change, not a codebase-wide search for credential reads.
- Rotating a credential in local development remains a `.env` edit, with no
  ceremony added by this decision.

## Milestone note

Introduces no Milestone 2 code. The `SecretsProvider` interface lands with the
first component that actually needs a credential — the first real provider
adapter — since defining it against zero consumers would be designing an
interface with no evidence about its shape.

## Revisit when

The platform gains a deployed environment, a second person needing access, or
live exchange credentials — whichever comes first. Any one of the three is
sufficient reason to move to a managed backend.

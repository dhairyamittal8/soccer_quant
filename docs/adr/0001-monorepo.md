# ADR-0001 — Monorepo over polyrepo

- Status: Accepted
- Date: 2026-08-01
- Deciders: rohil@ercindia.com

## Context

`soccer_quant` spans a data layer, a model layer, pricing, risk, backtesting,
and a set of pipeline entry points. An obvious alternative structure is to
split these into separately versioned repositories — a `soccer-quant-data`
library, a `soccer-quant-models` library, and a thin application repo that
depends on both.

The forces at play:

- `core/` and `data/schemas/` are imported by *every* other layer. They are
  the definition of the system's vocabulary, and they will change most often
  in the early milestones, as real vendor payloads force revisions to the
  canonical schema.
- The team is currently one person. There is no second deploy cadence to
  protect, and no second consumer whose upgrade timeline needs decoupling.
- Cross-cutting changes are the norm right now, not the exception: adding a
  new canonical entity touches schemas, storage, validation, and tests in one
  logical change.

## Decision

Use a single repository, `src/`-layout, one installable package
(`soccer_quant`), with internal layering enforced by module boundaries and
import discipline rather than by package boundaries.

## Consequences

**Accepted willingly**

- One version, one lock file, one CI pipeline. A change to a canonical schema
  and its downstream consumers lands as one atomic, reviewable commit rather
  than a coordinated multi-repo release dance.
- Refactoring the shared vocabulary stays cheap, which matters because we
  *expect* the canonical schema to churn as real adapters are built (see
  `ARCHITECTURE.md` §8.2).

**Accepted as a cost**

- Layering is a convention the codebase must actively defend. Nothing at the
  packaging level stops `models/` from importing a concrete provider. We
  mitigate this with the dependency rule stated in `ARCHITECTURE.md` §3 and,
  where the boundary is load-bearing enough to be worth machine enforcement,
  with import linting (see ADR-0002, which does exactly that for the
  `nautilus_trader` boundary).
- If the platform later grows a genuinely independent deploy unit — the most
  likely candidate being a long-running live execution node with a different
  release cadence from the research library — this decision should be
  revisited. That is a scaling trigger, not a reason to pre-split now.

## Revisit when

Two or more people need to ship on independent cadences, or a deployed
component's release cycle becomes genuinely decoupled from the research
library's.

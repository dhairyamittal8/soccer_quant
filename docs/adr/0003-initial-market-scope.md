# ADR-0003 — Initial betting market scope and ordering

- Status: Accepted
- Date: 2026-08-02
- Deciders: rohil@ercindia.com

## Context

"Which markets do we price" is not a cosmetic choice. It determines what the
model layer must output, what the pricing layer must be able to devig, what
the risk layer must treat as correlated, and — most consequentially — whether
a model only needs an outcome distribution over {home, draw, away} or a full
joint distribution over scorelines.

Every market below the first requires a *goals* model, not merely a *result*
model. Getting the ordering right means the schema can express all of them
from day one while the modelling effort arrives in a sequence where each step
is a small increment on the last.

## Decision

Implement markets in this order:

| # | Market | Phase | What it requires from the model layer |
|---|---|---|---|
| 1 | Match Winner (1X2) | v1 | Outcome probabilities over {home, draw, away} |
| 2 | Over/Under 2.5 goals | v1 | Total-goals distribution |
| 3 | Both Teams To Score | v1 | Joint scoreline distribution (or an explicit dependence assumption) |
| 4 | Asian Handicap | Later | Joint scoreline distribution + goal-margin handling, incl. quarter lines |
| 5 | Draw No Bet | Later | 1X2 probabilities + void-on-draw settlement semantics |
| 6 | Correct Score | Future | Full scoreline distribution with usable tail accuracy |

Markets 1–3 are the v1 pricing surface. Markets 4–5 follow once the goals
models (Poisson/Dixon-Coles) are validated. Market 6 is explicitly future
work.

**Over/Under is scoped to the 2.5 line for v1**, not to arbitrary lines. The
*schema* carries the line as data from the start — see below — but the pricing
and model work targets 2.5 only, because it is by far the most liquid total
and adding further lines is a config/coverage change rather than a design
change once the total-goals distribution exists.

## Schema implications, binding on Milestone 2

The canonical market model must be able to express all six markets now, even
though only three are priced in v1. Retrofitting a market taxonomy after odds
data has been ingested against a narrower one would mean reprocessing history.

Two constraints follow, and they are the reason this ADR exists before any
schema is written:

1. **A market is a type plus its parameters, modelled so that illegal
   combinations cannot be constructed.** "Over/Under" without a line is
   meaningless; "Both Teams To Score" with a line is nonsense; a `DRAW`
   selection on an Asian Handicap market does not exist. A flat
   `(market_type: enum, line: float | None, selection: str)` triple makes all
   of those representable and pushes validation into every consumer. A
   discriminated union of typed market specifications makes them
   unrepresentable, and is what Milestone 2 implements.

2. **Settlement semantics belong to the market type, declared from the
   start.** These markets do not all settle win/lose:
   - Draw No Bet voids the stake on a draw.
   - Asian Handicap on a whole-number line pushes when the adjusted margin is
     exactly zero.
   - Asian Handicap on a quarter line splits the stake across two lines, so a
     single bet can half-win or half-lose.

   Pricing and risk are later milestones, but a taxonomy that cannot express
   "this outcome voided" or "this bet half-won" would have to be reopened to
   add them. The type carries that capability from Milestone 2; the code that
   *acts* on it arrives with the pricing layer.

## Consequences

- Milestone 2 defines all six market types. It defines no pricing, no
  settlement logic, and no model output for any of them — only the vocabulary.
- The model interface must eventually expose a scoreline/goal-count
  distribution, not just 1X2 probabilities. `ARCHITECTURE.md` §6 already
  anticipates this; markets 2–6 are what make it mandatory rather than
  optional.
- Risk correlation rules must treat markets on the same fixture as correlated.
  A back on the home team and a back on over 2.5 in the same match are not
  independent positions, and the risk layer sizing them as if they were is a
  known way to quietly run several times the intended exposure on one event.

## Revisit when

A liquidity or edge analysis shows a market outside this list is worth more
than finishing the ones in it — the most plausible candidates being
first-half markets or alternative Over/Under lines.

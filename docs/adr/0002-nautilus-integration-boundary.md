# ADR-0002 — NautilusTrader as execution and backtesting engine, behind a one-way integration boundary

- Status: Accepted
- Date: 2026-08-02
- Deciders: rohil@ercindia.com
- Related: ADR-0007 (Gold is canonical)

## Context

The platform needs an event-driven backtesting engine and a live execution
stack: order lifecycle management, fill reconciliation, position and portfolio
accounting, and a venue adapter for at least one betting exchange. This is
well-trodden, easy to get subtly wrong, and expensive to debug with real money
attached — duplicate bets on retry, silently lost fills, position drift.

NautilusTrader is vendored in this workspace and ships all of it: a
`BacktestEngine`/`BacktestNode`, an `ExecutionEngine`, a `RiskEngine`, a
`Portfolio`, a `ParquetDataCatalog`, and an official Betfair adapter — Betfair
being the venue most relevant to this platform's roadmap.

The earlier design (`PLATFORM_ENGINEERING_DESIGN.md` §0.7, §8–§10) proposed
adopting Nautilus, but in a form that would have coupled us to it deeply: risk
management implemented as a *subclass* of Nautilus's `RiskEngine`, and the
Nautilus `ParquetDataCatalog` listed as one of the platform's stores. That
coupling buys convenience at the cost of portability — soccer-specific risk
rules would have imported Nautilus types, making them untestable and unusable
without the engine, and making a future engine swap a rewrite of the risk
layer rather than a rewrite of an adapter.

## Decision

Adopt NautilusTrader as the long-term execution and backtesting engine, under
four binding constraints:

1. **No forks, no patches, no vendored modifications.** Nautilus is consumed as
   an unmodified upstream dependency. Anything we wish it did differently is
   solved on our side of the boundary, or upstreamed as a contribution — never
   by editing its source in place. A patched vendor tree is unupgradeable, and
   an unupgradeable execution engine is a liability, not an asset.

2. **A single integration package is the only place allowed to import
   `nautilus_trader`.** All Nautilus contact lives in
   `src/soccer_quant/integrations/nautilus/`. Every other package —
   `core/`, `data/`, `models/`, `pricing/`, `risk/`, `backtest/`, `pipelines/` —
   must be importable, testable, and runnable with `nautilus_trader` absent
   from the environment entirely.

3. **The betting logic is ours; the engine is plumbing.** Prediction, pricing,
   staking, and risk *rules* are pure domain code operating on our canonical
   types. Nautilus supplies the event loop, order lifecycle, portfolio
   accounting, and venue connectivity around them. Concretely, this reverses
   the earlier design's §10 proposal: our risk rules are **not** a Nautilus
   `RiskEngine` subclass. They are pure functions/objects over our own
   `Order`/`Position`/`RiskLimit` types, and the integration package wires them
   into Nautilus's risk path so they sit in the same non-bypassable event path
   as execution. The rule is enforced where it matters (in the engine's path)
   without the rule itself knowing the engine exists.

4. **The boundary is machine-enforced, not remembered.** An import-linting
   rule fails CI if `nautilus_trader` is imported from anywhere outside the
   integration package. This lands in the milestone that introduces
   `integrations/nautilus/`, not before there is anything to guard.

Direction of dependency, in one line:

```
domain (pure)  ←  integrations/nautilus/  →  nautilus_trader (unmodified)
```

The integration package depends on both sides. Neither side depends on it.

## Alternatives considered

**Build a bespoke execution and backtesting stack.** Rejected. Order
management, idempotent submission, fill reconciliation, and event-driven
simulation are solved problems with expensive failure modes and no edge in
them. Engineering effort belongs in the model, not in re-deriving an OMS.

**Adopt Nautilus deeply, subclassing its engines and using its types as our
domain model.** Rejected under this ADR's constraints. It is the faster path
in the first month and the expensive path thereafter: domain logic becomes
untestable without booting an engine, and the vendor's release cadence becomes
our release cadence.

**Adopt Nautilus only for backtesting, and hand-roll live execution.**
Rejected — it forfeits the single most valuable property on offer, sim/live
parity, which is precisely the thing that makes a backtest number trustworthy.

## Consequences

**Gained**

- A mature, tested execution and simulation kernel, plus a Betfair adapter, at
  the cost of an integration layer rather than a rewrite.
- Sim/live parity: the same strategy code path runs in backtest and live, with
  only the execution client swapped.
- Portability. If Nautilus is ever outgrown or abandoned, the blast radius is
  one package. The models, pricing, staking, risk rules, canonical schemas,
  and the entire data layer are untouched.
- Domain code stays unit-testable in milliseconds, with no engine, no message
  bus, and no event loop in the test path.

**Cost, accepted**

- A translation layer must be written and maintained: our canonical types ⇄
  Nautilus `Data`/`Instrument`/`Order` types. This is real, ongoing work, and
  it is the price of the portability above.
- Some Nautilus features are awkward to reach through a boundary rather than
  by subclassing. Where that friction appears, the resolution is to widen the
  adapter, not to leak Nautilus types inward.
- Betting markets are not a native fit for an instrument/venue model designed
  for financial exchanges. Mapping a fixture-market-selection into Nautilus's
  instrument model is an open design problem for the integration milestone,
  and it is deliberately *not* solved in this ADR — solving it early, against
  an unbuilt data layer, would be speculation.

## Revisit when

Nautilus's instrument model proves genuinely incapable of expressing exchange
betting markets, or the maintenance cost of the translation layer exceeds the
cost of the execution stack it replaces.

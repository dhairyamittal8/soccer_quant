# ADR-0015 — `LiveTradingLoop` tracks its own approved-order exposure

- Status: Accepted
- Date: 2026-08-08
- Deciders: rohil@ercindia.com
- Related: ADR-0012 (push event stream), ADR-0013 (in-process terminal
  dashboard), ROADMAP M12 (`risk/gate.py`'s `FixtureCorrelationLimit`)

## Context

`LiveTradingLoop.update_positions(positions)` has existed since M14
commit 3, and `_on_event`/`_price_and_publish` already thread `self._positions`
into every `gate.evaluate` call so `FixtureCorrelationLimit` can see
same-fixture exposure across markets. Nothing calls `update_positions`
except `terminal/__main__.py`'s demo-only `_sync_positions` bus subscriber,
added in the M14 commit 4 QA pass specifically to make the *demo* dashboard
show a capped correlation limit correctly. Neither the M14 commit 3
integration test's `Wiring` class nor any other real caller feeds approved
orders back.

The consequence, recorded verbatim in `docs/HANDOFF_M14.md`: *"cumulative
exposure was never actually capped regardless of the configured limit"* for
every caller except the one with the demo's own hand-wired subscriber. A
risk limit that silently does nothing unless a caller remembers to wire a
separate feedback subscriber is not a limit; it is a limit-shaped no-op
waiting for someone to notice their fixture exposure was never actually
bounded. `HANDOFF_M14.md`'s own Open Question 1 asks directly whether this
is "a gap in `LiveTradingLoop` itself (should it own its own position
bookkeeping...)" and blocks M14's completion commit on answering it.

The loop already computes, on every tick, exactly the information needed:
each recommendation's `RiskDecision.approved_stake` *is* what the gate just
allowed staked. Nothing downstream knows this before the loop does, and
nothing upstream can supply it faster than the loop already has it.

## Decision

**`LiveTradingLoop` folds its own approved orders into `self._positions`
automatically**, immediately after computing each book's recommendations,
under `self._lock`. `positions_from_orders`-equivalent aggregation
(sum staked by `fixture_id`) is applied incrementally rather than via a
stored `Order` list, since the loop only ever needs the aggregate, not the
detail `risk/gate.py`'s own `positions_from_orders` exists to derive it
from elsewhere.

This happens strictly *after* a book's recommendations are computed and
gated, not before: every selection in one book is still gated against the
exposure snapshot taken at the top of that tick (`_on_event`'s existing
`bankroll, positions = self._bankroll, self._positions` read, unchanged),
so a fixture's own new order can never count against itself, and multiple
selections re-priced from one book tick see one consistent snapshot —
exactly today's behavior, just no longer silently starved of updates.

**`positions`/`update_positions` keep their existing signatures and their
existing meaning as an externally-supplied view** — seed exposure the loop
did not itself observe (a prior session's still-open bets, a future
real-settlement reconciliation), and `update_positions` still *replaces*
the current view wholesale, exactly as today. What changes is that this is
no longer the *only* way exposure reaches `self._positions`: the loop's own
approvals now compose additively on top of whatever was last set this way,
instead of requiring a caller to read the loop's own output back in.

**`terminal/__main__.py`'s `_sync_positions` subscriber is removed.** It
was a workaround for exactly this gap, scoped to the demo entry point per
`HANDOFF_M14.md`'s own note ("this fix lives only in the demo entry point").
Its removal, with the correlation limit still correctly capping exposure in
the demo, is the proof this is now a property of `LiveTradingLoop` itself
rather than of one caller's wiring.

## Alternatives considered

**Leave it as an integration-layer responsibility, documented more
loudly.** Rejected: every real and test caller of `LiveTradingLoop` today
either doesn't wire it (the M14 commit 3 `Wiring` test double) or
duplicates the same reconstruction from published events the loop itself
already has (the demo's `_sync_positions`, reading `TerminalState.portfolio()`
back out). A responsibility every caller must independently reinvent from
the loop's own output is a defect in the loop's own contract, not a
documentation gap.

**A dedicated `Portfolio`/ledger object shared between the loop and the
terminal.** Rejected as more machinery than the problem needs: the gate
only ever consumes the aggregate per-fixture stake, which is exactly what
`self._positions` already is. `TerminalState.portfolio()` keeps its own
independent read of the same event stream for *display* purposes (the
full `Order` list, position count, etc.) — a legitimate second view over
the same public events, not a second source of truth the gate depends on.

## Consequences

- `FixtureCorrelationLimit` (or any future `RiskRule`) is now actually
  enforced across ticks for every caller of `LiveTradingLoop`, not only one
  that separately wires a feedback subscriber.
- `LiveTradingLoop.__init__`'s `positions` parameter is documented as a
  *seed*, not the full picture going forward — a caller that expected
  `update_positions` to be the only mutator of exposure will now see it
  grow on its own as the loop approves orders. This is the intended fix,
  not a regression: previously that "no growth" was the bug.

## Revisit when

A real settlement feed closes positions (M14/M15's own open limitation):
at that point `self._positions` needs to *shrink* on settlement, not only
grow on approval, and `update_positions` becomes the natural place a
settlement subscriber reconciles the loop's self-tracked view against
reality — not a new mechanism, the existing override applied to a new
caller.

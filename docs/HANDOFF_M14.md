# Handoff — Milestone 14 (Live Pricing / Paper Trading Loop)

Written at the end of the session that shipped M14 commit 4 (the live
trading dashboard) and its same-day QA/bugfix follow-up. For whoever
(human or Claude) picks this up next.

## Current state

- **Milestone:** M14 — Live Pricing / Paper Trading Loop
- **Current commit:** `75fc1c2` (`main`, pushed, `origin/main` in sync)
- **Previous commit:** `bcdb77c` — M14 commit 4 itself (the dashboard);
  `75fc1c2` is a same-day fix-forward on top of it, not a new milestone
  commit number
- **Repo state:** clean. `git status` shows nothing but pre-existing,
  pre-session untracked tool artifacts (`.claude/`, `CLAUDE.md`,
  `graphify-out/`) that this session did not create and left untouched.

## What's complete

**M14 commits 1–4, all shipped and on `main`:**

| Commit | What | Hash |
|---|---|---|
| 1 | Live pricing loop core — predictions → sized paper recommendations | `f8b3560` |
| 2 | Replay odds provider + live event stream (`streaming/`, ADR-0012) | `ff35cc1` |
| 3 | `LiveTradingLoop` — fully event-driven, odds in → recommendations out | `3d44b24` |
| 4 | Live trading dashboard — in-process `Textual` terminal (ADR-0013) | `bcdb77c` |
| 4 fix | Same-day QA pass: 7 real bugs found and fixed (see below) | `75fc1c2` |

**The M14 commit 4 fix pass, in detail** (this is the bulk of today's
work and the part most worth reading before touching `terminal/`):

Ran the shipped dashboard against a real `ReplayOddsProvider` +
`LiveTradingLoop` at 1x/5x/10x/MAX speed and under a synthetic
thousands-of-updates stress case, profiled it with `cProfile`, and read
`EventBus.failures` directly rather than trusting a green test suite.
Found and fixed:

1. System health latency was `published_at - occurred_at` (event age,
   not processing cost) — nonsense for replayed data (hundreds of
   millions of ms). Now a monotonic-clock measurement of actual
   dispatch time.
2. `TerminalState._evaluations` was an unbounded list — Monte Carlo
   recompute cost grew with total session history. Bounded via
   `mc_risk_window` (default 200).
3. Monte Carlo ran synchronously on the publishing thread, throttling
   the feed under load (violates ADR-0012's own "must not halt a
   trading loop"). Moved to a dedicated single-thread executor.
4. `RecommendationPanel` rebuilt its full ~200-row table on every
   event — 55%+ of total CPU was inside Textual's own `DataTable`
   rendering. Display capped at the most recent 40 rows.
5. No repaint rate cap, compounding #4. Fixed with a 15 Hz
   `set_interval` that flushes dirty topics — **ADR-0014**, new today.
6. `call_from_thread(self._dirty_topics.add, topic)` raised
   `ValueError: no signature found for builtin` every single time —
   silently swallowed into `EventBus.failures`, never crashed, never
   logged anywhere visible. Cross-thread repaints from a real feed
   thread straight-up never worked until this was caught by reading
   `bus.failures` directly. Fixed with a plain Python wrapper method
   (`_mark_dirty`).
7. A real crash: the repaint timer's callback firing after a panel's
   child widget was torn down mid-shutdown (`NoMatches`, uncaught).
   Fixed with three layers: timer stopped in `on_unmount`, an
   `is_running` guard, `NoMatches` caught as the last line of defense.

Plus two found by reading rendered output, not metrics:

8. Nothing fed approved positions back into
   `LiveTradingLoop.update_positions` — `FixtureCorrelationLimit`
   always saw zero existing exposure, so cumulative exposure was
   **never actually capped** regardless of the configured limit.
   Fixed in `terminal/__main__.py`'s demo wiring with a position-sync
   subscriber. **This fix lives only in the demo entry point — see
   Open Questions.**
9. `Sortino: inf` rendered Python's raw float spelling; unrounded
   `Decimal` values leaked 8+ decimal places into activity-log text.
   Both fixed. RISK/PORTFOLIO panels also silently truncated content
   at realistic terminal sizes — wrapped in `VerticalScroll`.

Verified post-fix: 4 consecutive full replay runs, zero dropped events,
zero bus failures, sub-millisecond real latency, ~4x throughput
improvement (8 → 32-35 events/sec sustained under the stress case).

**Test suite:** 1512 passed, 3 skipped, 98% overall coverage.
`terminal/` package: `state.py` 99%, `app.py` 99%, `__main__.py` 96%,
`__init__.py` 100%. 5 new regression tests today lock in the Monte
Carlo bound, inf/nan formatting, the incremental fixtures-table update
path, and the teardown-race fix.

## Architectural decisions made today

- **ADR-0013** (from the earlier session, referenced here for
  continuity): in-process `Textual` TUI over the `EventBus`, not a
  browser dashboard — ADR-0012 explicitly deferred a WebSocket/SSE
  transport ("no UI yet").
- **ADR-0014** (new today): cap dashboard repaints to a fixed 15 Hz
  rate, decoupled from event arrival rate. `TerminalState` still
  applies every event synchronously with no timer in that path — only
  the *screen redraw* is rate-capped, the same distinction every real
  terminal or GUI draws between data rate and frame rate. Full
  reasoning and the `cProfile` numbers that forced it are in the ADR.

Neither ADR was edited after acceptance, per this project's own rule
("ADRs are immutable once accepted ... superseded by a new ADR, not
edited in place").

## Known limitations (all currently true, all documented in code)

- **Realized P&L and CLV are not shown as numbers.** No settlement
  feed reaches the live loop; CLV tracking (M11 commit 3) is not
  wired into it. Both panels say so explicitly rather than showing a
  fabricated figure.
- **Risk panel numbers are a Monte Carlo simulation, not a realized
  track record.** Always labelled "Simulated" in the UI.
- **No kickoff countdown, live score, or human-readable fixture
  name.** `OddsQuote` carries no such field; no fixture-metadata
  lookup is wired in. `fixture_id` (a `CanonicalId`) is what's shown.
- **`TerminalState._orders` (the portfolio ledger) is unbounded by
  design.** A position can only close via settlement, which doesn't
  exist yet, so every approved order is "still open" forever as far
  as the dashboard can know. Real memory-growth concern for a very
  long session; not silently capped, because capping would misreport
  real exposure.
- **The position-feedback fix (item 8 above) lives only in
  `terminal/__main__.py`'s demo wiring**, not in `TerminalState` or
  `LiveTradingLoop` itself — see Open Questions.
- **The dashboard's own synthetic stress case is adversarial**: the
  QA harness's generator moves all three prices on every tick (never
  republishes unchanged), which is far more recommendation churn than
  any real market produces. Even post-fix, that specific worst case
  doesn't finish a full 3600-quote run inside a 150s budget. Realistic
  markets (with the "republished unchanged" case `pipelines.live_loop`
  already optimizes for) are nowhere near this.

## Open questions for the next session

1. **Where should position-feedback (`update_positions`) actually
   live?** Today it's demo-only wiring in `terminal/__main__.py`,
   deliberately kept out of `TerminalState` to preserve its read-only
   contract (ADR-0013). But *every* real caller of `LiveTradingLoop`
   needs this wiring or `FixtureCorrelationLimit` is silently
   toothless — including the M14 commit 3 integration test's own
   `Wiring` class, which also never calls it. Is this a gap in
   `LiveTradingLoop` itself (should it own its own position bookkeeping
   from approved orders, rather than requiring an external caller to
   feed it back), or is it correctly an integration-layer
   responsibility that just needs documenting more loudly? Needs a
   decision, possibly an ADR, before a real deployment.
2. **Is M14 commit 4 (dashboard) actually "in scope" for M14 per
   `docs/ROADMAP.md`'s own one-paragraph M14 description**, which
   never mentions a UI? It was built at explicit user request this
   session, with ADR-0013 justifying *how* (in-process TUI) but not
   revisiting *whether* it belongs to this milestone's numbering.
   Doesn't block anything technically; matters for how "M14 complete"
   gets recorded.
3. **No real `ModelRegistry`/`ExperimentTracker`/`StreamingDataProvider`
   has ever been exercised against the dashboard** — only the
   in-memory stand-ins `terminal/__main__.py` and the test suites use.
   The Postgres-backed registry/tracker implementations exist (M13)
   and are unit/integration tested on their own, but nobody has run
   the dashboard against them together. Worth doing before this is
   treated as more than a demo.

## What M14 commit 5 needs to do

Following the M11/M12/M13 pattern (each milestone's last commit is
`docs: mark Milestone N complete`, e.g. `ddea05d` for M13): if the
answer to Open Question 2 is "yes, the dashboard is part of M14,"
commit 5 is that completion commit —

- Update `docs/ROADMAP.md` to mark M14 complete (M11/M12/M13 all show
  the pattern to follow).
- Tag `milestone-14`.
- No new code — this project's own completion-commit convention is
  documentation and a tag, not a feature.

If the answer to Open Question 1 turns out to require a real fix
(moving position-feedback out of demo-only code), that should be its
own commit *before* the completion commit, with an ADR if it changes
`LiveTradingLoop`'s public contract.

**Do not start this without first resolving Open Questions 1 and 2** —
both change what "commit 5" actually contains.

## What M15 needs to do

Per `docs/ROADMAP.md`: "Data freshness monitoring, model performance
drift over time, and production-grade CI/CD (deployment, not just
test/lint/build)." Nothing from today's session narrows this further.
Two things this session surfaced that M15 should probably absorb
rather than reinvent:

- The dashboard's **System Health panel** already tracks event
  throughput, latency, and dropped events in-process — a natural seam
  if M15's monitoring needs to export the same signals externally
  (e.g., to Prometheus/Grafana) rather than only display them.
- The **position-feedback gap** (Open Question 1) is a correctness
  issue, not a monitoring one, and should likely be resolved before or
  independent of M15, not folded into it.

## Anything future me should know

- `terminal/` has no production `ModelRegistry`/`ExperimentTracker`
  wiring yet (see Open Question 3) — don't assume `terminal/__main__.py`
  is representative of a real deployment, it's explicitly demo-shaped
  and says so in its own docstring.
- The QA harness and profiling scripts used this session were ad hoc,
  lived in the scratchpad directory, and have been deleted — the
  findings are fully captured in commit `75fc1c2`'s message and in
  this document. If similar manual QA is needed again, it's worth
  writing a small reusable version of that harness into `scripts/`
  rather than starting from scratch — the pattern (wire real
  `LiveTradingLoop` + `ReplayOddsProvider` + `DashboardApp` under
  `Textual`'s headless `run_test`, drive load from a background
  thread, read `bus.failures` directly) is what caught every real bug
  today; a smaller/synthetic test never would have.
- `RiskSnapshot`/`SystemHealthSnapshot` field docstrings in
  `terminal/state.py` are the source of truth for what each number
  means (simulated vs. realized, processing latency vs. event age) —
  read those before changing anything that touches them.

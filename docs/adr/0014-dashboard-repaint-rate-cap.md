# ADR-0014 — Cap dashboard repaints to a fixed rate, decoupled from event rate

- Status: Accepted
- Date: 2026-08-07
- Deciders: rohil@ercindia.com
- Related: ADR-0013 (in-process terminal dashboard), ADR-0012 (push event stream)

## Context

ADR-0013 shipped `DashboardApp` calling each affected panel's
`refresh_from` synchronously, once per bus event — "every redraw is
triggered by an arriving event." Running the shipped dashboard against a
real replay at sustained load (M14 commit 4's own manual QA pass, done
immediately after that commit merged) found this throttling the trading
loop itself: `cProfile` against a 300-tick synthetic replay at
`PlaybackSpeed.MAX` showed **55%+ of total CPU time inside Textual's own
`DataTable` rendering** (`_render_cell`, `_get_row_renderables`, the
`_compositor` pipeline) — not in this codebase's own logic, which
profiled as negligible by comparison.

The mechanism: a `DataTable` mutation (`update_cell`, `add_row`, `clear`)
invalidates that widget's visible viewport, and Textual re-renders it on
the next screen paint. Calling `refresh_from` once per bus event means a
book that ticks 300 times a second is asked to repaint 300 times a
second, each repaint re-rendering every visible row of every affected
table — most of which look identical to the previous repaint because
nothing in that row changed on that particular event. Wall-clock time
on a short synthetic stress case went from a low-hundreds-events/sec
target down to single digits once the recommendation feed and Monte
Carlo fixes (also part of this QA pass) were no longer the bottleneck —
this was.

## Decision

`DashboardApp` decouples *when `TerminalState` is updated* from *when the
screen repaints*, in favour of a fixed repaint rate.

`_on_stream_event` no longer calls `_repaint_for` directly. It marks the
event's `Topic` dirty in a `set[Topic]`. A `set_interval` timer, started
in `on_mount` at `_REPAINT_HZ` (15 Hz — comfortably above "every second or
faster"), calls `_flush_repaints`: if nothing is dirty, it returns
immediately; otherwise it repaints exactly the panels the dirty topics
touch, once, using whatever `TerminalState` holds *at that instant* — not
a queued backlog of every intermediate state.

**This is not the polling ADR-0012 and ADR-0013 both reject.** `TerminalState`'s
own subscription still applies every single event synchronously, in full,
with no timer anywhere in that path — no event is ever missed, delayed,
or coalesced at the *data* layer, and `EventBus.sequence`/`.failures`
still see every one. The `set_interval` here asks "what already arrived
that the screen has not shown yet," never "did anything happen" — the bus
still does 100% of the pushing. What is capped is strictly the *rendering*
rate, the same distinction a video game draws between simulation tick
rate and frame rate, or a real trading terminal draws between market data
throughput and its own screen refresh.

## Alternatives considered

**Make `DataTable` updates cheaper instead of rarer.** `FixturesPanel`
already uses `update_cell` rather than a full rebuild, and the
recommendation feed's display depth was capped in the same QA pass
(`RecommendationPanel._DISPLAY_LIMIT`). Neither eliminates the underlying
cost: `cProfile` shows Textual re-rendering the *visible viewport* on
every mutation regardless of whether that mutation was a single-cell
`update_cell` or a full `clear`+rebuild — cheaper mutations reduce the
work per repaint, not the number of repaints, and at high event rates the
repaint count is what dominates.

**A lower fixed rate.** Rejected as unnecessary: 15 Hz is far above what
a human eye resolves on a text terminal and comfortably clears "every
second or faster," while still cutting repaint count by roughly two
orders of magnitude against the stress case that exposed the problem.

**No cap, rely on Textual's own scheduler to coalesce.** This is what
ADR-0013 shipped, and the measurement above is what it costs under
sustained load.

## Consequences

- A panel may show data that is up to one repaint interval (~67 ms at 15
  Hz) old. `TerminalState` itself is never stale — only the screen can
  lag behind it by a bounded, small amount.
- `DashboardApp`'s module docstring and `_REPAINT_HZ`'s own docstring
  carry this reasoning going forward; ADR-0013 is left exactly as
  written, per this project's own rule that an ADR is superseded rather
  than edited once accepted.
- Tests that assert on rendered widget content after publishing an event
  must drive `_flush_repaints()` (directly, or by advancing past one
  `_REPAINT_HZ` interval) rather than assume the previous synchronous-per-event
  behaviour.

## Revisit when

A panel's own rendering (not the surrounding event volume) becomes the
bottleneck at 15 Hz, or a real deployment needs a different balance
between staleness and CPU cost than 15 Hz strikes.

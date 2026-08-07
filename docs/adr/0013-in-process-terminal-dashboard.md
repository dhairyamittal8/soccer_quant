# ADR-0013 — An in-process terminal dashboard, not a browser UI, for M14

- Status: Accepted
- Date: 2026-08-06
- Deciders: rohil@ercindia.com
- Related: ADR-0012 (push event stream and one in-process bus)

## Context

M14 commit 3 shipped a live/paper trading loop with no consumer an operator
can actually watch: recommendations are published to `Topic.RECOMMENDATION`
and otherwise go nowhere. ADR-0012 anticipated exactly this gap and answered
it in advance, twice:

> "A live stream is consumed by the pricing loop *and*, shortly, by an
> operator-facing terminal that must also see recommendations, bankroll
> movement, EV and CLV changes, risk decisions, and logs."

> "**WebSockets now.** Deliberately not built: there is no UI yet, and a
> transport chosen before its consumer exists is a guess. The bus interface
> is what a WebSocket or SSE fan-out will sit behind."

A browser dashboard needs exactly the transport ADR-0012 declined to build:
a WebSocket or SSE fan-out to carry `EventBus` events out of the process,
plus a frontend stack (`pyproject.toml` has none — this repo is Python
only, ADR-0002's Nautilus boundary aside). Building both now, to serve one
first consumer, is the transport-chosen-before-its-consumer-exists mistake
ADR-0012 already named, one milestone early.

## Decision

**The terminal runs in-process, in the same Python process as the trading
loop, subscribed directly to the same `EventBus`.** No transport, no
frontend stack, no second process. `Textual` (`textualize/textual`) is the
library: a Python TUI framework with a CSS-like styling model, reactive
widgets, and an async runtime that renders efficient diffs rather than
redrawing the whole screen on every update — the properties an every-tick
odds feed needs from a rendering layer, without adding a browser.

This is `soccer_quant.terminal`, new alongside `pipelines/`, `pricing/`,
and `risk/`. It depends on `streaming/` (subscribes to the bus),
`pipelines.live_loop`/`pipelines.live_pricing` (reads `RecommendationUpdate`
and its `BetRecommendation`), `risk.simulation`/`risk.metrics` (composes
the existing Monte Carlo and portfolio-metrics functions, described below),
and `risk.gate` (reads `RiskDecision`, builds `Position`s via the existing
`positions_from_orders`). It never depends on `data/storage`, `models/`, or
`registry`/`experiment` beyond what a `RecommendationUpdate` already carries
— the dashboard is a read-only view over what the loop publishes, not a
second path to any of those layers.

### Two topics have producers; the dashboard reads exactly those two

Only `Topic.ODDS` (M14 commit 2) and `Topic.RECOMMENDATION` (M14 commit 3)
have a real producer today. `Topic.BANKROLL`, `Topic.EXPECTED_VALUE`,
`Topic.CLOSING_LINE_VALUE`, `Topic.RISK`, `Topic.MODEL_DECISION`, and
`Topic.LOG` remain declared and unproduced, exactly as ADR-0012 left them.
This commit does not add producers for any of them. Every panel is built
from what `OddsUpdate` and `RecommendationUpdate` already carry:

- **Live Fixtures / Market Monitor** read `LiveOddsBook` state built the
  same way `LiveTradingLoop` builds it — `OddsUpdate.quote` per arrival —
  plus the previous price per runner, kept by the dashboard itself, for a
  movement indicator. No fixture-metadata store (kickoff time, team names)
  is wired in; `OddsQuote` carries no such field today (`fixture_id` is an
  opaque `CanonicalId`), so the fixture identity shown is the ID itself.
  Wiring a `Fixture` lookup for human-readable names and kickoff countdowns
  is real future work, not simulated here with invented data.
- **Recommendation feed, Portfolio, Activity log** read
  `RecommendationUpdate` directly: EV, Kelly fraction, stake, confidence
  (`recommendation.prediction.confidence`), model version and lineage
  (`RecommendationUpdate.lineage`), and the risk gate's own disposition
  (`RiskDecision.vetoed`/`.shrunk`) are all already on it. The dashboard's
  position ledger is `risk.gate.positions_from_orders` over the `Order`s it
  has observed be approved — the same function `risk/gate.py` already
  defines for this exact purpose, not a second implementation of "what is
  open."
- **Risk panel** composes `risk.simulation.monte_carlo_bankroll_simulation`
  over the accumulated `ExpectedValue`s from actionable recommendations,
  using the loop's own current bankroll and staking policy, and derives
  Sharpe/Sortino/max-drawdown/VaR/CVaR from that result via
  `risk.metrics.returns_from_bankroll_paths` and `.maximum_drawdown` —
  exactly the adapters `metrics.py` defines for a simulated path
  distribution rather than a realized one. Labelled **"Simulated (Monte
  Carlo, N paths)"** in the UI, not "Realized": `pricing.settlement` is the
  only module in this codebase that produces a *realized* P&L, and nothing
  settles a live paper bet today. Realized P&L and CLV panels report `—`
  ("no settlement feed") rather than a fabricated number — this repository
  distinguishes real numbers from simulated ones (§8's own review
  discipline), and a dashboard is not exempt from it.
- **System health** reads `EventBus.sequence` (throughput, computed from a
  rolling timestamp window — an event-triggered computation, not a poll)
  and `EventBus.failures` (dropped/failed deliveries) directly; both are
  already public on `EventBus`. Latency per event is `published_at -
  occurred_at`, already on every `StreamEvent`.

### Thread bridging, not polling

The bus may deliver from a feed thread (ADR-0012, and `LiveTradingLoop`'s
own docstring). Textual owns an asyncio event loop on its own thread.
`TerminalState` — the framework-agnostic aggregator every panel reads — is
internally lock-protected exactly as `LiveOddsBook` and `LiveTradingLoop`
already are, so applying an event to it is thread-safe regardless of which
thread the bus delivered on. The Textual `App` then decides, per event,
whether it is already running on the app's own thread (the common case in
tests and in the replay demo) or must marshal via `call_from_thread` (the
common case with a real feed on its own thread) — recorded once at
`on_mount` via `threading.get_ident()`. No `set_interval` timer drives any
panel; every redraw is triggered by an arriving event, matching the loop's
own "latency is a function call, not a poll interval."

## Alternatives considered

**A browser dashboard now (React/Next.js + WebSocket/SSE).** Rejected:
requires building the exact transport ADR-0012 declined, plus a frontend
stack this repository has never needed, to serve one first operator. When
the terminal genuinely needs to run out-of-process — a second remote
viewer, not just this operator's own shell — the bus gains a
transport-backed implementation behind the same `EventBus` interface
(ADR-0012's own "Revisit when"), and this package's `TerminalState`
already being decoupled from `Textual`'s widgets means only the transport
and the rendering layer change, not the event-handling logic.

**`rich` alone, no `Textual`.** `rich` renders one frame; it has no
widget tree, no reactive diffing, and no layout/focus model. Getting
"comfortably handle updates every second or faster" with "no unnecessary
rerenders" out of it means hand-rolling exactly what `Textual` (built on
`rich`) already provides.

**Fabricating realized P&L / CLV from live prices as a stand-in.** Rejected:
there is no mark-to-market module in this codebase, and inventing one
inside a dashboard would put real-looking numbers on screen that no other
part of the system could reproduce or audit — the opposite of "every
component composes existing modules."

## Consequences

- `terminal/` is a new top-level package. `pyproject.toml` gains one new
  runtime dependency, `textual`.
- No new bus topic, no new payload type, no change to `EventBus`'s public
  interface.
- Realized P&L, CLV, and fixture kickoff/score remain visibly unavailable
  in the dashboard until, respectively, settlement is wired into the live
  loop, CLV tracking (M11 commit 3) is wired into it, and a fixture
  metadata lookup is passed in — each a real future commit, not something
  this one should simulate.

## Revisit when

A second, remote viewer needs the dashboard (the bus needs a
transport-backed implementation per ADR-0012's own "Revisit when"), or
settlement/CLV are wired into the live loop and the panels that currently
read `—` gain a real producer to read instead.

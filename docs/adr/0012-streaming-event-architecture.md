# ADR-0012 — A push event stream alongside the pull provider port, and one in-process bus

- Status: Accepted
- Date: 2026-08-06
- Deciders: rohil@ercindia.com
- Related: ADR-0008 (single dataset-parameterised provider port), ADR-0010 (signal-time odds policy), ADR-0005 (storage split)

## Context

M14's live pricing loop needs odds that arrive, not odds that are fetched.
The existing `DataProvider` port (ADR-0008) is strictly pull and strictly
batch: `fetch_raw(dataset, params) -> RawBatch`, then `parse(raw) ->
Sequence[CandidateRecord]`. Nothing in it can express "a price just moved."

The data layer anticipated this without specifying it. `DatasetType`
already declares `MATCH_ODDS_LIVE`, and `UpdatePattern` already declares
`EVENT_STREAM` — *"Every observation is inherently new — odds movement.
There is no 'latest' to diff against, because each timestamped quote is a
distinct fact rather than a revision of a previous one."* The vocabulary
exists; the delivery mechanism does not.

Two further forces shape the decision now rather than later:

- **The consumer set is wider than ingestion.** A pull provider is called
  only by the ingestion pipeline. A live stream is consumed by the pricing
  loop *and*, shortly, by an operator-facing terminal that must also see
  recommendations, bankroll movement, EV and CLV changes, risk decisions,
  and logs. Designing the transport around odds alone would guarantee a
  redesign the moment the second consumer appears.
- **The first implementation is a replay, not a vendor.** No live odds
  vendor is contracted (ARCHITECTURE.md §8: live and exchange odds
  *"typically require paid API access"*). The first streaming provider
  replays already-ingested history. That is a deliberate ordering choice —
  it lets the loop, the stream, and the terminal all be built and tested
  against a deterministic feed before any money or credential is
  involved — but only pays off if the replay is indistinguishable from a
  real feed at the port boundary.

## Decision

### A separate `StreamingDataProvider` port, not an extension of `DataProvider`

Providers that serve an `EVENT_STREAM` dataset implement a second,
narrow Protocol:

```python
class StreamingDataProvider(Protocol):
    provider_id: str
    streamed_datasets: frozenset[DatasetType]
    def stream(self, dataset: DatasetType) -> Iterator[OddsUpdate]: ...
```

`DataProvider` is left exactly as it is. Adding a `stream()` method to it
would oblige every existing pull adapter — football-data.co.uk, Understat,
FPL, Open-Meteo, ClubElo — to implement or stub a method none of them can
serve, which is how a Protocol stops describing anything.

**This does not reopen ADR-0008.** That ADR rejected splitting the port by
*domain* (`MatchResultsProvider`, `OddsProvider`, `XgProvider`), and all
three of its arguments are about domain fragmentation: per-domain
Protocols had no consumer, real vendors are multi-domain, and policy
attaches to (provider, dataset). This split is along *transport* — pull
versus push — which is orthogonal to all three. One vendor remains one
object with one credential, one session, and one rate-limit budget; it
simply declares a second capability. A future Betfair adapter is one class
implementing both Protocols, `supported_datasets` and `streamed_datasets`
overlapping exactly where the vendor serves a dataset both ways.

### The stream emits canonical records, not raw payloads

`fetch_raw`/`parse` deliberately separate retrieval from translation so a
malformed row can be quarantined with a reason rather than aborting a
batch (§5.3.1). A stream keeps that discipline *inside* the adapter: a
real vendor implementation writes the raw frame to Bronze and runs it
through validation before publishing, exactly as an ingest does, because
Bronze is still the only audit anchor. What crosses the port is a
validated `OddsQuote`, because every consumer downstream of it — the
pricing loop, the terminal — needs canonical data, and having each of them
re-run parsing would put vendor shapes back into `pricing/` and `risk/`,
which §5 exists to prevent.

### Arrival time is recorded by the subscriber, not stamped onto the record

A replayed historical quote carries the `ingested_at` of its original
ingestion, which is typically *later* than the `observed_at` being
replayed — a season CSV lands in one batch months after the matches it
prices. A point-in-time read at the replay position would therefore filter
out every quote, and the obvious fixes are both wrong: re-stamping
`ingested_at` mutates provenance on a canonical record, and ignoring
`known_at` silently breaks the repository contract.

Instead `LiveOddsBook` — the stream-fed `RecordRepository[OddsQuote]` that
lets the stream compose with `pipelines.live_pricing.recommend` unchanged
— stores each quote alongside the instant it *arrived on the stream*, and
filters `known_at` against that. The stored record is never modified, and
the point-in-time guarantee holds for exactly the right reason: the system
genuinely did not know the fact until the stream delivered it.

### One in-process, synchronous event bus

`streaming/events.py` provides a single `EventBus`: typed topics,
callback subscription, monotonic per-bus sequence numbers, and both an
event time (`occurred_at`, the observation's own) and a publication time
(`published_at`, the bus's). Synchronous and in-process — publication is a
direct call into each subscriber, with no queue, no thread pool, and no
serialization on the hot path.

The two timestamps are what make replay indistinguishable from live at the
consumer: a subscriber charting odds movement keys off `occurred_at` and
behaves identically whether the event is arriving in real time or being
replayed at 50x. The sequence number is what lets a later UI detect a
dropped or out-of-order delivery rather than silently rendering a gap.

Topics are a `StrEnum` covering what the loop and terminal will publish:
odds, recommendation, bankroll, EV, CLV, risk, model decision, and log.
Only the odds payload is implemented here, because only odds has a
producer today — the rest are declared so subscription and routing are
already shaped for them, and adding one is a new payload type plus a
producer, never a change to the bus.

A subscriber that raises is isolated: the exception is captured and
delivery continues to the remaining subscribers. A terminal panel with a
rendering bug must not be able to halt a trading loop, which is the same
failure-isolation principle §5 applies to providers.

## Alternatives considered

**Extend `DataProvider` with `stream()`.** Rejected above: it forces five
adapters to carry a method none can implement.

**An async/`asyncio` bus.** Rejected for now. The loop is CPU-bound
composition over in-memory data with no I/O on the publication path, so an
event loop adds concurrency machinery and colours every function `async`
in exchange for nothing measurable. A real vendor's socket client is
naturally async and will own its own event loop *inside* the adapter,
publishing into this bus from it — the same containment `integrations/`
applies to Nautilus.

**A message broker (Redis, NATS, Kafka).** Rejected as premature
infrastructure, the same judgement §8.7 made about MLflow. There is one
process. When the terminal becomes a separate process, the bus gains a
transport-backed implementation behind this same interface; nothing that
publishes or subscribes changes.

**WebSockets now.** Deliberately not built: there is no UI yet, and a
transport chosen before its consumer exists is a guess. The bus interface
is what a WebSocket or SSE fan-out will sit behind.

## Consequences

- `streaming/` is a new top-level package, joining §4's layout. It depends
  on `core/` and `data/schemas/` only — never on `pricing/`, `risk/`, or
  `models/` — so that the layers which *publish* events depend on it
  rather than the reverse.
- The replay clock's controls (play, pause, resume, restart, seek,
  playback speed) are part of the provider-side abstraction, not the
  port. A real vendor feed has no such controls, and `StreamingDataProvider`
  must not imply otherwise; a consumer written against the port works
  identically against both.
- Replay ordering is deterministic and reproducible; only *pacing*
  consults a clock. At unbounded speed no clock is consulted at all, which
  is what makes the whole stack testable without sleeping.
- Bronze persistence for a real streaming vendor is that adapter's
  responsibility, stated here because the port does not enforce it. A
  streaming adapter that publishes without writing Bronze is violating
  §2's audit rule, not exploiting a gap in this ADR.

## Revisit when

The terminal moves out of process (the bus needs a transport-backed
implementation), or a contracted vendor's client turns out to need an
event loop that cannot be contained inside its adapter.

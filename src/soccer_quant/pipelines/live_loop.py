"""The live/paper trading loop: odds arrive, recommendations go out
(M14 commit 3).

Wires Commit 2's stream to Commit 1's pricing with nothing new in between.
The whole pipeline is one bus subscription -- there is no polling loop, no
timer, and no thread of its own. An odds event arriving *is* the trigger,
which is why the loop's latency is a function call rather than a poll
interval:

    OddsUpdate on Topic.ODDS
      -> LiveOddsBook.record_arrival
      -> incremental change check (this module)
      -> live_pricing.recommend: devig -> EV -> staking -> risk gate
      -> RecommendationUpdate on Topic.RECOMMENDATION

**Incremental, not recomputed.** A naive loop re-prices everything on
every tick. This one keeps the latest price per runner per watched book,
updated in O(1) from the event itself, and only calls `recommend` when
that book is both *complete* and *changed*. A feed republishing an
unchanged price -- the common case at high tick rates -- costs a dict
write and a tuple comparison, never a de-vig, a Kelly solve, or a risk
evaluation. Nothing rescans the repository to decide whether to act.

**One selection moving re-prices the whole book, immediately.** There is
no debounce and no wait for the rest of the book to catch up, and that is
deliberate rather than an oversight. A venue moving its home price while
draw and away lag is not a transient inconsistency to be smoothed over --
it is the book actually on offer, and those are precisely the moments
worth acting on, since the best price is usually available before the
remaining selections adjust. De-vigging that book is therefore correct,
not premature: it is the real overround at that instant.

The consequence for a *snapshot* feed, which republishes every selection
at one timestamp, is that a book whose three prices all move produces
three re-pricings rather than one. That is the honest cost of having no
timer: coalescing would mean waiting to see whether more of the book is
coming, and waiting is the polling this design exists to avoid. Each of
the three is a real market state, and the last is the settled one.

**The loop feeds the book itself**, rather than relying on
`LiveOddsBook.subscribe_to`. Two subscribers would make correctness depend
on subscription order -- the book must be written before the loop reads
it -- and that is a race waiting to be introduced by someone wiring them
up in the wrong order. One handler does both, in order, always. Do not
also call `book.subscribe_to(bus)`: the arrivals would be recorded twice.

**Failures are isolated by the bus, not swallowed here.** This loop's
handler raises freely -- an unregistered `model_version` reaching
`resolve_lineage` is exactly the condition M13 exists to make loud, and
suppressing it would defeat that. What stops one bad watch taking down
the feed is `EventBus`'s own delivery isolation (ADR-0012): the exception
is captured in `bus.failures` and every other subscriber still receives
the event. An operator watches `failures`; a second fixture priced by a
properly registered model keeps trading.

Nothing here places an order. The output is a recommendation, which is
what keeps this loop *paper* by construction rather than by a
configuration flag (ADR-0006's paper/live account separation governs the
commit that actually executes, and this module still touches no
credential).
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import Market, Runner
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import DecimalOdds, UtcDatetime
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.experiment.ports import ExperimentTracker
from soccer_quant.pipelines.live_pricing import BetRecommendation, ModelLineage, recommend
from soccer_quant.pricing.overround import raw_implied_probabilities
from soccer_quant.registry.ports import ModelRegistry
from soccer_quant.risk.gate import Position, RiskDecision, RiskGate
from soccer_quant.risk.staking import StakingPolicy, full_kelly_fraction
from soccer_quant.streaming.book import LiveOddsBook
from soccer_quant.streaming.events import EventBus, OddsUpdate, StreamEvent, Subscription, Topic


@dataclass(frozen=True, slots=True)
class WatchKey:
    """One book the loop prices: a fixture's market at one bookmaker.

    The unit of both subscription and change detection. A bookmaker is
    part of the identity because overround removal is only meaningful
    within a single venue's book (`live_pricing`'s own docstring), so two
    bookmakers pricing one fixture-market are two independent books.
    """

    fixture_id: CanonicalId
    market: Market
    bookmaker: str


@dataclass(frozen=True, slots=True)
class RecommendationUpdate:
    """What the loop publishes on `Topic.RECOMMENDATION`.

    Carries every field a consumer needs to act or display without
    recomputing anything: the pricing evaluation, the risk disposition,
    and the model lineage are all resolved by the time this is published.
    A subscriber that had to re-derive the implied probability or the
    Kelly fraction would be duplicating capital-affecting arithmetic on
    the render path, which is how two components come to disagree about
    the same bet.
    """

    recommendation: BetRecommendation
    implied_probability: float
    """The book's raw implied probability for this selection, `1 / price`,
    *before* overround removal -- `pricing.overround`'s own
    `raw_implied_probabilities`. Distinct from
    `market_probability`, which is this figure with the book's margin
    stripped; a consumer comparing the two sees the vig directly."""

    kelly_fraction: float
    """The full Kelly optimal fraction for this bet, `risk.staking
    .full_kelly_fraction`. Reported alongside the stake the configured
    policy actually proposed, so ADR-0004's deliberate 25% haircut is
    visible rather than implicit."""

    @property
    def fixture_id(self) -> CanonicalId:
        return self.recommendation.prediction.fixture_id

    @property
    def runner(self) -> Runner:
        return self.recommendation.prediction.runner

    @property
    def bookmaker(self) -> str:
        return self.recommendation.bookmaker

    @property
    def price(self) -> DecimalOdds:
        """The raw quoted odds this was priced against."""
        return self.recommendation.evaluation.price

    @property
    def model_probability(self) -> float:
        return self.recommendation.evaluation.model_probability

    @property
    def market_probability(self) -> float:
        """The book's de-vigged opinion."""
        return self.recommendation.evaluation.market_probability

    @property
    def edge(self) -> float:
        return self.recommendation.evaluation.edge

    @property
    def expected_value(self) -> float:
        return self.recommendation.evaluation.expected_value

    @property
    def stake(self) -> Decimal:
        """What the risk gate actually allows staked; `0` if vetoed."""
        return self.recommendation.recommended_stake

    @property
    def risk_decision(self) -> RiskDecision:
        return self.recommendation.decision

    @property
    def model_version(self) -> str:
        return self.recommendation.lineage.model_version

    @property
    def lineage(self) -> ModelLineage:
        """Full experiment lineage: run, dataset version, feature version,
        and seed (M13)."""
        return self.recommendation.lineage

    @property
    def is_actionable(self) -> bool:
        return self.recommendation.is_actionable


def _watch_key(prediction: Prediction, bookmaker: str) -> WatchKey:
    return WatchKey(
        fixture_id=prediction.fixture_id,
        market=prediction.runner.market,
        bookmaker=bookmaker,
    )


@dataclass
class _Watch:
    """One registered book, plus the state that makes updates incremental."""

    key: WatchKey
    predictions: tuple[Prediction, ...]
    latest_prices: dict[Runner, DecimalOdds]
    last_priced: tuple[DecimalOdds, ...] | None = None

    def signature(self) -> tuple[DecimalOdds, ...] | None:
        """This book's prices in prediction order, or `None` if incomplete.

        `None` is not an error: a venue legitimately prices one selection
        before the others, and a partial book cannot be de-vigged
        (`live_pricing.latest_quotes`' own reasoning). The loop simply has
        nothing to act on yet.
        """
        prices: list[DecimalOdds] = []
        for prediction in self.predictions:
            price = self.latest_prices.get(prediction.runner)
            if price is None:
                return None
            prices.append(price)
        return tuple(prices)


class LiveTradingLoop:
    """Prices watched books as their odds arrive, and publishes the result.

    Thread-safe: the bus may deliver from a feed thread while another
    registers a watch or updates the bankroll.
    """

    def __init__(
        self,
        *,
        bus: EventBus,
        book: LiveOddsBook,
        registry: ModelRegistry,
        tracker: ExperimentTracker,
        policy: StakingPolicy,
        gate: RiskGate,
        bankroll: Decimal,
        positions: Sequence[Position] = (),
    ) -> None:
        """
        Args:
            bus: Where odds arrive and recommendations are published.
            book: Fed by this loop -- see the module docstring on why the
                loop writes it rather than subscribing it separately.
            registry, tracker: Resolve model lineage (M13).
            policy: Sizes each selection (M12).
            gate: Disposes of each proposed order (M12).
            bankroll: Current bankroll, for staking and the gate.
            positions: A *seed* exposure the gate reasons about -- open
                positions this loop did not itself observe (a prior
                session's still-open bets, a future real-settlement
                reconciliation). Every order this loop itself gets
                approved is folded in automatically on top of this seed
                as it publishes (ADR-0015); `update_positions` remains
                available to replace the whole view, e.g. once a real
                settlement feed needs to reconcile it.
        """
        self._bus = bus
        self._book = book
        self._registry = registry
        self._tracker = tracker
        self._policy = policy
        self._gate = gate
        self._bankroll = bankroll
        self._positions = tuple(positions)

        self._watches: dict[WatchKey, _Watch] = {}
        self._subscription: Subscription | None = None
        self._lock = threading.RLock()
        self._published = 0

    @property
    def published_count(self) -> int:
        """How many recommendations have been published."""
        with self._lock:
            return self._published

    @property
    def bankroll(self) -> Decimal:
        with self._lock:
            return self._bankroll

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._subscription is not None

    def watch(self, predictions: Sequence[Prediction], *, bookmaker: str) -> WatchKey:
        """Register one fixture-market book to price as its odds arrive.

        Args:
            predictions: Every selection of one fixture's one market, from
                one model -- the same coherent-book requirement
                `live_pricing.recommend` enforces, and it enforces it
                again on every call rather than trusting this one.
            bookmaker: Which venue's book to price.

        Returns:
            The `WatchKey` this book is tracked under. Re-watching the same
            key replaces the previous predictions -- a model producing a
            fresh probability for a fixture supersedes its earlier one --
            and clears the change-detection state so the new predictions
            are priced against the next update rather than being
            suppressed as unchanged.

        Raises:
            DomainError: If `predictions` is empty or spans more than one
                fixture-market.
        """
        if not predictions:
            raise DomainError("cannot watch an empty prediction set")

        keys = {_watch_key(prediction, bookmaker) for prediction in predictions}
        if len(keys) != 1:
            raise DomainError(
                f"every prediction must belong to one fixture-market book, got {len(keys)}"
            )

        key = keys.pop()
        seeded = self._prices_from_book(predictions, bookmaker)
        with self._lock:
            existing = self._watches.get(key)
            if existing is not None:
                # A re-watch keeps what it already has: those prices came
                # from the stream and are at least as current as the book.
                seeded = {**seeded, **existing.latest_prices}
            self._watches[key] = _Watch(
                key=key,
                predictions=tuple(predictions),
                latest_prices=seeded,
                last_priced=None,
            )
        return key

    def _prices_from_book(
        self, predictions: Sequence[Prediction], bookmaker: str
    ) -> dict[Runner, DecimalOdds]:
        """Latest known price per runner for this book, from arrivals
        already recorded.

        A one-time scan at registration, deliberately off the hot path: a
        book watched after its prices began arriving should be priced on
        the next update rather than waiting for every selection to tick
        again, which on a slow-moving market could be a long time. Reads
        with no cutoff because everything the book holds arrived on the
        stream and is therefore already known.
        """
        wanted = {prediction.runner for prediction in predictions}
        latest: dict[Runner, OddsQuote] = {}
        for quote in self._book.iter_records():
            if quote.bookmaker != bookmaker or quote.runner not in wanted:
                continue
            current = latest.get(quote.runner)
            if current is None or quote.observed_at >= current.observed_at:
                latest[quote.runner] = quote
        return {runner: quote.price for runner, quote in latest.items()}

    def unwatch(self, key: WatchKey) -> None:
        """Stop pricing a book. Idempotent."""
        with self._lock:
            self._watches.pop(key, None)

    def update_bankroll(self, bankroll: Decimal) -> None:
        """Change the bankroll staking and the gate size against.

        Does not re-price on its own: the next odds update carries the new
        bankroll through. Re-pricing every watched book on a bankroll
        change would be exactly the recomputation this loop avoids, and a
        stake sized against a bankroll from moments ago is not yet wrong.
        """
        with self._lock:
            self._bankroll = bankroll

    def update_positions(self, positions: Sequence[Position]) -> None:
        """Replace the open exposure the risk gate reasons about with an
        externally-supplied view -- seed exposure this loop did not itself
        observe (a prior session's still-open bets, a future real-
        settlement reconciliation), never the only way exposure gets here
        (ADR-0015): every order this loop itself gets approved is folded in
        automatically, in `_price_and_publish`. A call here replaces the
        current view wholesale; the loop's own approvals continue to
        compose additively on top of whatever is set from this point on.
        """
        with self._lock:
            self._positions = tuple(positions)

    def _record_approved_exposure(self, decisions: Sequence[RiskDecision]) -> None:
        """Fold each decision's approved stake into `self._positions`,
        aggregated by fixture -- the same sum `risk.gate.positions_from_orders`
        computes from a stored `Order` list, applied incrementally since
        the loop only ever needs the running total, not the detail
        (ADR-0015).

        Called once per book tick, strictly *after* every selection in that
        book has already been gated against the pre-tick snapshot
        (`_on_event`'s `bankroll, positions = self._bankroll, self._positions`
        read), so a fixture's own new order never counts against itself.
        A `0`-stake (vetoed) decision contributes nothing, matching
        `positions_from_orders`' own treatment of an order with no stake.
        """
        if not decisions:  # pragma: no cover - the one call site already returns on empty
            return
        with self._lock:
            totals = {position.fixture_id: position.staked for position in self._positions}
            for decision in decisions:
                if decision.approved_stake <= Decimal("0"):
                    continue
                fixture_id = decision.order.prediction.fixture_id
                totals[fixture_id] = totals.get(fixture_id, Decimal("0")) + decision.approved_stake
            self._positions = tuple(
                Position(fixture_id=fixture_id, staked=staked)
                for fixture_id, staked in totals.items()
            )

    def start(self) -> Subscription:
        """Subscribe to odds events. Idempotent -- returns the existing
        subscription if already running."""
        with self._lock:
            if self._subscription is None:
                self._subscription = self._bus.subscribe(self._on_event, topics=[Topic.ODDS])
            return self._subscription

    def stop(self) -> None:
        """Unsubscribe. Idempotent."""
        with self._lock:
            if self._subscription is not None:
                self._subscription.cancel()
                self._subscription = None

    def _on_event(self, event: StreamEvent) -> None:
        """The entire pipeline, triggered by one arriving odds event.

        Deliberately the only entry point: there is no timer and no poll.
        A non-`OddsUpdate` payload on the odds topic is ignored rather
        than assumed, since the bus does not enforce payload type.
        """
        payload = event.payload
        if not isinstance(payload, OddsUpdate):
            return

        quote = payload.quote
        self._book.record_arrival(quote, known_from=event.occurred_at)

        key = WatchKey(
            fixture_id=quote.fixture_id,
            market=quote.runner.market,
            bookmaker=quote.bookmaker,
        )

        with self._lock:
            watch = self._watches.get(key)
            if watch is None:
                # An unwatched book: the arrival is still recorded above,
                # so watching it later prices against a warm book rather
                # than waiting for every selection to tick again.
                return

            watch.latest_prices[quote.runner] = quote.price
            signature = watch.signature()
            if signature is None or signature == watch.last_priced:
                # Incomplete, or unchanged since the last pricing. The
                # common case at high tick rates, and the whole reason
                # this check exists before `recommend` rather than after.
                return
            watch.last_priced = signature

            predictions = watch.predictions
            policy, gate = self._policy, self._gate
            bankroll, positions = self._bankroll, self._positions

        self._price_and_publish(
            predictions,
            key=key,
            as_of=event.occurred_at,
            policy=policy,
            gate=gate,
            bankroll=bankroll,
            positions=positions,
        )

    def _price_and_publish(
        self,
        predictions: tuple[Prediction, ...],
        *,
        key: WatchKey,
        as_of: UtcDatetime,
        policy: StakingPolicy,
        gate: RiskGate,
        bankroll: Decimal,
        positions: tuple[Position, ...],
    ) -> None:
        """Run Commit 1's pricing and publish each result.

        Called outside the lock: `recommend` does real work and publishing
        fans out to every subscriber, and holding the loop's lock across
        either would let one slow panel block the next odds event from
        being recorded.
        """
        recommendations = recommend(
            predictions,
            odds=self._book,
            registry=self._registry,
            tracker=self._tracker,
            policy=policy,
            gate=gate,
            bankroll=bankroll,
            bookmaker=key.bookmaker,
            as_of=as_of,
            positions=positions,
        )

        if not recommendations:
            return

        # Fold this book's own approved stakes into the exposure the *next*
        # tick's gate call sees (ADR-0015) -- after every selection above
        # was gated against the pre-tick snapshot, never before, so this
        # book's own orders cannot count against themselves.
        self._record_approved_exposure(
            [recommendation.decision for recommendation in recommendations]
        )

        # One call for the whole book, not one per selection:
        # `raw_implied_probabilities` takes a complete book by contract
        # (it raises below two prices), and the recommendations are
        # already in book order.
        implied = raw_implied_probabilities(
            [recommendation.evaluation.price for recommendation in recommendations]
        )

        for recommendation, implied_probability in zip(recommendations, implied, strict=True):
            self._bus.publish(
                Topic.RECOMMENDATION,
                RecommendationUpdate(
                    recommendation=recommendation,
                    implied_probability=implied_probability,
                    kelly_fraction=full_kelly_fraction(recommendation.evaluation),
                ),
                occurred_at=as_of,
            )

        with self._lock:
            self._published += len(recommendations)

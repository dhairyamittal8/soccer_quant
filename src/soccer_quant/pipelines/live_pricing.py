"""The live pricing / paper trading loop's core: predictions in, sized and
risk-disposed paper bet recommendations out, each carrying full lineage
back to the model registry (M14 commit 1).

`pipelines/` is where this belongs by the documented layout
(`ARCHITECTURE.md` §4, "CLI entry points wiring layers together"), and this
module is the `price-live`/`size-bet` entry point `pipelines/__init__.py`
has named since Milestone 1. It wires together what M10-M13 already built
and adds no new capability of its own:

    Prediction (M5/M10)
      -> latest book from one bookmaker (M3 odds repository)
      -> expected_values: devig + EV + edge (M11)
      -> propose_and_dispose: stake, then risk gate (M12)
      -> BetRecommendation + ModelLineage (M13)

Every step is an existing, tested function called unchanged. Nothing here
re-implements pricing, staking, or risk, and nothing here places an order:
a recommendation is the output, which is what makes this loop *paper* by
construction rather than by a configuration flag. Order placement against a
real venue is a later commit's problem, and ADR-0006's rule that paper and
live credentials are different accounts entirely is what will govern it --
this module touches no credential at all.

**Two deliberate scope boundaries, both with a reason.**

*One bookmaker per recommendation.* Overround removal is only meaningful
within a single book: a "book" assembled by taking each selection's best
price across several bookmakers has no coherent overround to remove, and
de-vigging it manufactures an edge that no single venue was ever offering.
So `latest_quotes` resolves one named bookmaker's complete book, and
`recommend` prices against that. Choosing the best executable price across
several venues is real work and genuinely belongs to this milestone's
execution side, but it is best-execution logic layered *on top of*
per-book pricing, not a different way of doing the pricing itself.

*Live's odds cutoff is not backtest's.* ADR-0010 fixes the signal-time rule
for Backtest v1 -- `observed_at` **strictly** before `prediction_timestamp`
-- and it exists to stop a backtest pricing against a quote that only
appeared after the moment it claims to have decided. Live has no such
hazard: `as_of` *is* now, and a quote observed at this instant is precisely
the price a bettor can actually take. So `latest_quotes` admits
`observed_at <= as_of`, and the point-in-time guarantee is carried entirely
by `known_at=as_of` -- the system may only use what it had actually
ingested by the decision instant. ADR-0010's own wording scopes its rule to
the backtest ("For each Prediction, Backtest v1 selects..."), so this is a
different question answered for a different context, not a departure from
it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import DecimalOdds, UtcDatetime
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.experiment.ports import ExperimentTracker
from soccer_quant.pricing.expected_value import ExpectedValue, expected_values
from soccer_quant.pricing.overround import proportional_overround_removal
from soccer_quant.registry.ports import ModelRegistry
from soccer_quant.risk.gate import Position, RiskDecision, RiskGate, propose_and_dispose
from soccer_quant.risk.staking import StakingPolicy


@dataclass(frozen=True, slots=True)
class ModelLineage:
    """Everything behind a recommendation's model, resolved once per call.

    The reason M13 exists, assembled into one value: given a
    recommendation, the model that produced it, the training run that
    produced *that*, and the exact data snapshot, feature version, and
    random seed behind the run are all present without a second lookup
    (`ARCHITECTURE.md` §8.8).
    """

    model_version: str
    model_family: str
    experiment_run_id: str
    dataset_version_id: str
    feature_set_version: str
    random_seed: int | None


@dataclass(frozen=True, slots=True)
class BetRecommendation:
    """One sized, risk-disposed paper bet recommendation.

    Deliberately carries the *whole* decision rather than only its
    conclusion: the pricing evaluation that justified it, the risk gate's
    disposition including any cap it applied, and the model lineage behind
    it. A recommendation that recorded only its final stake would be
    unauditable after the fact -- and this is the record a live loop is
    accountable for.
    """

    prediction: Prediction
    bookmaker: str
    evaluation: ExpectedValue
    decision: RiskDecision
    lineage: ModelLineage
    decided_at: UtcDatetime

    @property
    def recommended_stake(self) -> Decimal:
        """What the risk gate actually allows staked -- `0` if vetoed."""
        return self.decision.approved_stake

    @property
    def is_actionable(self) -> bool:
        """Whether this recommendation proposes staking anything at all.

        False covers both a negative-EV selection staking never proposed
        for and one the risk gate vetoed outright; the two are
        distinguishable via `decision.vetoed` and `evaluation.expected_value`,
        and both are worth recording rather than dropping.
        """
        return self.recommended_stake > Decimal("0")


def resolve_lineage(
    model_version: str,
    *,
    registry: ModelRegistry,
    tracker: ExperimentTracker,
) -> ModelLineage:
    """Walk `model_version` back to the training run that produced it.

    Raises:
        ModelRegistryError: If `model_version` is not registered. Loud by
            design -- a live loop pricing with a model nothing knows the
            provenance of is exactly what M13 exists to prevent.
        ExperimentRunError: If the registered entry cites a run the tracker
            has no record of.
    """
    entry = registry.require(model_version)
    run = tracker.require(entry.experiment_run_id)
    return ModelLineage(
        model_version=entry.model_version,
        model_family=entry.model_family,
        experiment_run_id=run.run_id,
        dataset_version_id=run.dataset_version_id,
        feature_set_version=run.feature_set_version,
        random_seed=run.random_seed,
    )


def latest_quotes(
    predictions: Sequence[Prediction],
    odds: RecordRepository[OddsQuote],
    *,
    bookmaker: str,
    as_of: UtcDatetime,
) -> tuple[OddsQuote, ...] | None:
    """One `bookmaker`'s latest quote for each prediction's runner, as of
    `as_of`, in `predictions`' own order.

    Market-agnostic on purpose, exactly as `pricing.expected_values` is:
    the runners come from the predictions themselves, so a Match Winner
    book of three and an Over/Under or Both Teams To Score book of two are
    resolved by the same code with no market-specific branch.

    Returns:
        One quote per prediction, or `None` if this bookmaker is missing a
        price for any of them as of `as_of`. `None` rather than a partial
        book because a partial book cannot be de-vigged -- an incomplete
        book's implied probabilities do not sum to the overround the
        removal step exists to strip, so pricing against one would silently
        overstate edge on every selection it did have.
    """
    resolved: list[OddsQuote] = []
    for prediction in predictions:
        candidates = [
            quote
            for quote in odds.iter_records(known_at=as_of)
            if quote.fixture_id == prediction.fixture_id
            and quote.runner == prediction.runner
            and quote.bookmaker == bookmaker
            and quote.observed_at <= as_of
        ]
        if not candidates:
            return None
        resolved.append(max(candidates, key=lambda quote: quote.observed_at))
    return tuple(resolved)


def _require_one_book(predictions: Sequence[Prediction]) -> None:
    """Reject a prediction set that is not one fixture's single market.

    `expected_values` pairs probabilities with prices positionally and
    de-vigs them as one book. Handing it two fixtures' predictions, or two
    markets on one fixture, produces a number that looks like an edge and
    means nothing -- so the mistake is refused here rather than priced.
    """
    if not predictions:
        raise DomainError("cannot price an empty prediction set")

    fixtures = {prediction.fixture_id for prediction in predictions}
    if len(fixtures) != 1:
        raise DomainError(
            f"every prediction must be for one fixture, got {len(fixtures)}: "
            "a de-vigged book spans exactly one fixture's one market"
        )

    markets = {prediction.runner.market for prediction in predictions}
    if len(markets) != 1:
        raise DomainError(
            f"every prediction must be for one market, got {len(markets)}: "
            "prices from different markets are not one book and cannot be de-vigged together"
        )

    versions = {prediction.model_version for prediction in predictions}
    if len(versions) != 1:
        raise DomainError(
            f"every prediction must come from one model_version, got {len(versions)}: "
            "a recommendation's lineage cannot cite two models"
        )

    runners = {prediction.runner for prediction in predictions}
    if len(runners) != len(predictions):
        raise DomainError(
            "every prediction must be for a distinct runner: a book cannot "
            "price one selection twice"
        )


def recommend(
    predictions: Sequence[Prediction],
    *,
    odds: RecordRepository[OddsQuote],
    registry: ModelRegistry,
    tracker: ExperimentTracker,
    policy: StakingPolicy,
    gate: RiskGate,
    bankroll: Decimal,
    bookmaker: str,
    as_of: UtcDatetime,
    positions: Sequence[Position] = (),
    devig: Callable[[Sequence[DecimalOdds]], Sequence[float]] = proportional_overround_removal,
) -> tuple[BetRecommendation, ...]:
    """Price, size, and risk-dispose one fixture-market book.

    Args:
        predictions: Every selection of one fixture's one market, from one
            model -- typically `models.evaluation.match_winner_predictions`'
            own output. Validated as one coherent book; see
            `_require_one_book`.
        odds: Silver odds repository, read point-in-time as of `as_of`.
        registry: Resolves `model_version` to its registry entry (M13).
        tracker: Resolves that entry's run to the data/config/seed behind
            it (M13).
        policy: Sizes each selection (M12).
        gate: Disposes of each proposed order (M12).
        bankroll: Current bankroll, passed to both staking and the gate.
        bookmaker: Whose book to price against -- one venue, per this
            module's docstring on why a cross-venue "book" is not one.
        as_of: The decision instant. Both the point-in-time cutoff for
            reading odds and the recommendation's own `decided_at`, since
            for a live decision they are the same moment.
        positions: Currently open exposure the gate reasons about, e.g.
            from `risk.gate.positions_from_orders`.
        devig: Overround removal, passed through to `expected_values`.

    Returns:
        One `BetRecommendation` per prediction, in `predictions`' order --
        including negative-EV and gate-vetoed ones, which are recorded
        rather than filtered. A live loop that silently dropped everything
        it declined to bet could not explain afterwards why it did not bet;
        callers wanting only actionable ones filter on `is_actionable`.

        Empty if `bookmaker` has no complete book for this market as of
        `as_of` -- the live analogue of the backtest engine's own
        `price_unavailable` outcome, and a normal event rather than an
        error: a venue simply may not be pricing this market yet.

    Raises:
        DomainError: If `predictions` is not one fixture's single market
            from one model, with one prediction per distinct runner.
        ModelRegistryError, ExperimentRunError: Per `resolve_lineage`.
    """
    _require_one_book(predictions)

    quotes = latest_quotes(predictions, odds, bookmaker=bookmaker, as_of=as_of)
    if quotes is None:
        return ()

    lineage = resolve_lineage(predictions[0].model_version, registry=registry, tracker=tracker)

    evaluations = expected_values(
        [prediction.predicted_probability for prediction in predictions],
        [quote.price for quote in quotes],
        devig=devig,
    )

    recommendations: list[BetRecommendation] = []
    for prediction, evaluation in zip(predictions, evaluations, strict=True):
        decision = propose_and_dispose(
            policy,
            evaluation,
            prediction,
            gate=gate,
            positions=positions,
            bankroll=bankroll,
        )
        recommendations.append(
            BetRecommendation(
                prediction=prediction,
                bookmaker=bookmaker,
                evaluation=evaluation,
                decision=decision,
                lineage=lineage,
                decided_at=as_of,
            )
        )
    return tuple(recommendations)

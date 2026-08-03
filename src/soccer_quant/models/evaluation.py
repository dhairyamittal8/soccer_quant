"""M6 Commit 4: calibration and evaluation of Match Winner probability
sources — the Poisson and Dixon-Coles models, the bookmaker's own implied
probabilities, and the Elo baseline — against each other.

Brier score, log loss, and the calibration curve are computed by reusing
`backtest.engine.evaluate` directly: every source's probabilities are
converted into the same `Prediction` stream M5 built that harness for
("the harness every later model is judged against"), rather than
duplicating its metrics here. `models.metrics.ranked_probability_score` is
the one metric that harness does not provide (it scores per-selection, RPS
needs a fixture's full outcome distribution at once), so it is computed
separately in `evaluate_match_winner_source` and reported alongside.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from soccer_quant.backtest.engine import EvaluationResult, evaluate
from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities
from soccer_quant.models.metrics import ranked_probability_score

_PREDICTION_CONFIDENCE = 1.0
"""`Prediction.confidence` for every prediction this module builds.

None of the M6 models produce a separate trust signal distinct from the
probability itself (unlike, say, a crosswalk resolution's fuzzy-match
score), so this is the "no discount" value rather than an arbitrary guess.
"""

_MIN_PREDICTED_PROBABILITY = 1e-10
"""Floor applied before constructing a `Prediction`.

`Prediction.predicted_probability` requires a value strictly greater than
0, but a source's probability can legitimately compute to exactly 0.0 in
floating point for a sufficiently lopsided fixture (the Elo baseline's
sigmoid saturates; `ScorelineMatrix` truncates its grid). Flooring here —
the same value `backtest.engine._EPSILON` clamps toward for its own log-loss
calculation — turns that underflow into a vanishingly small but valid
probability rather than a validation error at the harness boundary.
"""


def match_winner_predictions(
    fixture_id: CanonicalId,
    probabilities: MatchWinnerProbabilities,
    *,
    model_version: str,
    feature_set: str,
    feature_set_version: str,
    prediction_timestamp: UtcDatetime,
) -> tuple[Prediction, ...]:
    """`probabilities` as three canonical `Prediction`s (home, draw, away),
    ready for `backtest.engine.evaluate`."""
    return tuple(
        Prediction(
            fixture_id=fixture_id,
            runner=MatchWinnerRunner(selection=selection),
            model_version=model_version,
            prediction_timestamp=prediction_timestamp,
            predicted_probability=max(
                probabilities.probability(selection), _MIN_PREDICTED_PROBABILITY
            ),
            confidence=_PREDICTION_CONFIDENCE,
            feature_set=feature_set,
            feature_set_version=feature_set_version,
        )
        for selection in MatchWinnerSelection
    )


def bookmaker_implied_probabilities(
    fixture_id: CanonicalId,
    odds: RecordRepository[OddsQuote],
    *,
    as_of: UtcDatetime,
) -> MatchWinnerProbabilities | None:
    """The bookmaker's own de-vigged Match Winner probabilities for one
    fixture, from the latest known quote per selection as of `as_of`.

    Proportional overround removal only — each selection's raw implied
    probability (1 / decimal odds) is normalized so the three sum to 1.
    This is a minimal comparator for this evaluation, not the pricing
    layer's own overround removal (proportional *and* Shin's method,
    docs/ARCHITECTURE.md §7), which is built out in its own milestone with
    expected value and CLV alongside it.

    Returns:
        `None` if fewer than all three Match Winner selections have a known
        quote as of `as_of` — an incomplete book cannot be de-vigged.
    """
    latest: dict[MatchWinnerSelection, OddsQuote] = {}
    for quote in odds.iter_records(known_at=as_of):
        if quote.fixture_id != fixture_id or not isinstance(quote.runner, MatchWinnerRunner):
            continue
        selection = quote.runner.selection
        current = latest.get(selection)
        if current is None or quote.observed_at > current.observed_at:
            latest[selection] = quote

    if len(latest) < len(MatchWinnerSelection):
        return None

    implied = {selection: 1.0 / float(quote.price) for selection, quote in latest.items()}
    total = sum(implied.values())
    return MatchWinnerProbabilities(
        home=implied[MatchWinnerSelection.HOME] / total,
        draw=implied[MatchWinnerSelection.DRAW] / total,
        away=implied[MatchWinnerSelection.AWAY] / total,
    )


def _actual_selection_index(result: MatchResult) -> int:
    """0 (away), 1 (draw), or 2 (home) — the ordering
    `MatchWinnerProbabilities.ordered_for_rps` uses."""
    margin = result.full_time.goal_margin
    if margin > 0:
        return 2
    if margin < 0:
        return 0
    return 1


@dataclass(frozen=True, slots=True)
class SourceEvaluation:
    """Calibration and accuracy metrics for one Match Winner probability
    source over an evaluation set: `backtest.engine`'s Brier score, log
    loss, and calibration curve, plus this module's Ranked Probability
    Score."""

    name: str
    backtest: EvaluationResult
    mean_ranked_probability_score: float
    fixture_count: int


def evaluate_match_winner_source(
    name: str,
    probabilities_by_fixture: Mapping[CanonicalId, MatchWinnerProbabilities],
    *,
    odds: RecordRepository[OddsQuote],
    results: RecordRepository[MatchResult],
    prediction_timestamp: UtcDatetime,
    bins: int = 10,
) -> SourceEvaluation:
    """Evaluate one probability source — a model, the bookmaker, or the Elo
    baseline — over every fixture it has probabilities for.

    Args:
        name: Identifies this source; used as both `Prediction.model_version`
            and `Prediction.feature_set` for the predictions this builds.
        probabilities_by_fixture: This source's `MatchWinnerProbabilities`
            for each fixture to evaluate.
        odds: Silver odds repository, passed straight through to
            `backtest.engine.evaluate` for its signal-time price lookup.
        results: Silver match-result repository — both `backtest.engine
            .evaluate`'s ground truth and this function's own source of the
            actual outcome for RPS.
        prediction_timestamp: The instant these predictions are dated at,
            for signal-time odds eligibility (`backtest.engine`'s own
            contract).
        bins: Calibration curve bin count, passed through to
            `backtest.engine.evaluate`.

    Returns:
        The combined `SourceEvaluation`.

    Raises:
        RecordNotFoundError: If a fixture has no finished result in
            `results` — mirrors `backtest.engine.evaluate`'s own contract
            that a missing outcome is a data dependency error, not a
            silently skipped row.
    """
    predictions: list[Prediction] = []
    rps_values: list[float] = []

    for fixture_id, probabilities in probabilities_by_fixture.items():
        predictions.extend(
            match_winner_predictions(
                fixture_id,
                probabilities,
                model_version=name,
                feature_set=name,
                feature_set_version="v1",
                prediction_timestamp=prediction_timestamp,
            )
        )

        result_id = derive_canonical_id(EntityType.MATCH_RESULT, fixture_id)
        result = results.get(result_id)
        if result is None:
            raise RecordNotFoundError(f"no result for fixture {fixture_id}")
        actual_index = _actual_selection_index(result)
        rps_values.append(ranked_probability_score(probabilities.ordered_for_rps(), actual_index))

    backtest_result = evaluate(predictions, odds=odds, results=results, bins=bins)
    mean_rps = sum(rps_values) / len(rps_values) if rps_values else 0.0

    return SourceEvaluation(
        name=name,
        backtest=backtest_result,
        mean_ranked_probability_score=mean_rps,
        fixture_count=len(probabilities_by_fixture),
    )

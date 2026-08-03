"""Backtest Engine v1: probability-only evaluation against signal-time odds.

Evaluates a sequence of `Prediction` objects against the actual outcomes of
the fixtures they predict, using only odds that were observed and known
strictly before each prediction's `prediction_timestamp` (ADR-0010). No
betting, staking, bankroll, or execution logic lives here — this is the
harness that measures whether a model's probabilities are calibrated and
whether those probabilities would have identified value at the price
available at signal time.

M5 scope is Match Winner (1X2) predictions only. Other markets are
representable in the canonical `Prediction` but are not evaluated here.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import log

from soccer_quant.core.exceptions import RecordNotFoundError
from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerRunner, MatchWinnerSelection
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.odds import OddsQuote
from soccer_quant.data.storage.ports import RecordRepository

_EPSILON = 1e-10
"""Smallest probability treated as non-zero for log-loss calculations."""

_DEFAULT_BINS = 10
"""Default number of calibration bins."""


@dataclass(frozen=True, slots=True)
class PredictionOutcome:
    """The evaluation result for one prediction."""

    prediction: Prediction
    actual_outcome: int  # 1 if the predicted selection occurred, 0 otherwise
    signal_time_quote: OddsQuote | None
    """The latest odds observed strictly before `prediction_timestamp`, or
    `None` if no eligible quote existed."""
    price_unavailable: bool


@dataclass(frozen=True, slots=True)
class CalibrationBin:
    """One calibration bin: predicted probabilities vs. actual frequency."""

    bin_index: int
    lower_bound: float
    upper_bound: float
    count: int
    mean_predicted_probability: float
    actual_frequency: float


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    """Aggregated backtest metrics over a set of predictions."""

    predictions: tuple[PredictionOutcome, ...]
    brier_score: float
    log_loss: float
    calibration_curve: tuple[CalibrationBin, ...]
    price_available_count: int
    price_unavailable_count: int

    @property
    def prediction_count(self) -> int:
        return len(self.predictions)


def _clamped(probability: float) -> float:
    """Clamp probability away from 0 and 1 to avoid log(0)."""
    if probability < _EPSILON:
        return _EPSILON
    if probability > 1.0 - _EPSILON:
        return 1.0 - _EPSILON
    return probability


def _outcome_for_match_winner(result: MatchResult, selection: MatchWinnerSelection) -> int:
    """1 if the full-time score matches the 1X2 selection, 0 otherwise."""
    if selection is MatchWinnerSelection.HOME:
        return 1 if result.full_time.home > result.full_time.away else 0
    if selection is MatchWinnerSelection.AWAY:
        return 1 if result.full_time.away > result.full_time.home else 0
    # DRAW
    return 1 if result.full_time.home == result.full_time.away else 0


def _actual_outcome(prediction: Prediction, result: MatchResult) -> int:
    """Resolve the prediction's runner to a binary outcome using the result."""
    runner = prediction.runner
    if isinstance(runner, MatchWinnerRunner):
        return _outcome_for_match_winner(result, runner.selection)
    raise ValueError(
        "M5 backtest engine evaluates Match Winner predictions only; "
        f"got {runner.market.market_type.value!r}"
    )


def _signal_time_quote(
    prediction: Prediction,
    odds: RecordRepository[OddsQuote],
) -> OddsQuote | None:
    """Latest eligible quote for the prediction, or `None` if none exists.

    Eligibility requires both:
    - `observed_at` < `prediction_timestamp` — the quote is from before the
      prediction was made, so it is a genuine pre-prediction price.
    - `ingested_at` <= `prediction_timestamp` — the system knew about it by
      the time the prediction was made (point-in-time correctness).
    """
    cutoff = prediction.prediction_timestamp
    candidates = [
        quote
        for quote in odds.iter_records(known_at=cutoff)
        if quote.fixture_id == prediction.fixture_id
        and quote.runner == prediction.runner
        and quote.observed_at < cutoff
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda quote: quote.observed_at)


def _metric_values(outcomes: Sequence[PredictionOutcome]) -> tuple[float, float]:
    """Brier score and log loss over all outcomes."""
    n = len(outcomes)
    if n == 0:
        return 0.0, 0.0

    brier = 0.0
    log_loss = 0.0
    for outcome in outcomes:
        probability = _clamped(outcome.prediction.predicted_probability)
        actual = outcome.actual_outcome
        brier += (probability - actual) ** 2
        log_loss -= actual * log(probability) + (1 - actual) * log(1.0 - probability)
    return brier / n, log_loss / n


def _calibration_curve(
    outcomes: Sequence[PredictionOutcome], bins: int
) -> tuple[CalibrationBin, ...]:
    """Binned reliability data: mean predicted probability vs. actual frequency.

    Empty bins are included with a count of 0 and frequencies of 0 so the
    curve shape is explicit rather than silently dropped.
    """
    if bins <= 0:
        raise ValueError("bins must be positive")

    width = 1.0 / bins
    bin_counts: list[int] = [0] * bins
    bin_probability_sums: list[float] = [0.0] * bins
    bin_actual_sums: list[int] = [0] * bins

    for outcome in outcomes:
        probability = outcome.prediction.predicted_probability
        idx = min(int(probability / width), bins - 1)
        bin_counts[idx] += 1
        bin_probability_sums[idx] += probability
        bin_actual_sums[idx] += outcome.actual_outcome

    curve: list[CalibrationBin] = []
    for i in range(bins):
        count = bin_counts[i]
        mean_probability = bin_probability_sums[i] / count if count > 0 else (i + 0.5) * width
        actual_frequency = bin_actual_sums[i] / count if count > 0 else 0.0
        curve.append(
            CalibrationBin(
                bin_index=i,
                lower_bound=i * width,
                upper_bound=(i + 1) * width,
                count=count,
                mean_predicted_probability=mean_probability,
                actual_frequency=actual_frequency,
            )
        )
    return tuple(curve)


def evaluate(
    predictions: Iterable[Prediction],
    *,
    odds: RecordRepository[OddsQuote],
    results: RecordRepository[MatchResult],
    bins: int = _DEFAULT_BINS,
) -> EvaluationResult:
    """Evaluate predictions against outcomes and signal-time odds.

    Args:
        predictions: The predictions to evaluate. Order is preserved in the
            returned per-prediction outcomes.
        odds: Silver odds repository. The engine selects the latest quote
            whose `observed_at` is strictly before each prediction's timestamp
            and whose `ingested_at` is at or before that timestamp.
        results: Silver match-result repository. The actual outcome is resolved
            from the result whose `fixture_id` matches the prediction.
        bins: Number of calibration bins.

    Returns:
        An `EvaluationResult` containing per-prediction outcomes, Brier score,
        log loss, calibration curve, and a count of how many predictions had no
        eligible signal-time quote.

    Raises:
        RecordNotFoundError: If a prediction's fixture has no finished result
            in `results` as of the prediction timestamp. A prediction without
            an outcome is not silently skipped; it is a data dependency error.
    """
    outcomes: list[PredictionOutcome] = []
    for prediction in predictions:
        # The actual outcome is ground truth, not a point-in-time fact relative
        # to the prediction: a backtest evaluates a pre-match prediction
        # against the result that was observed later. `known_at=None` means
        # "everything known now" (the evaluation time), which is the correct
        # read for the outcome without leaking anything into the prediction.
        result_id = derive_canonical_id(EntityType.MATCH_RESULT, prediction.fixture_id)
        result = results.get(result_id)
        if result is None:
            raise RecordNotFoundError(f"no result for fixture {prediction.fixture_id}")

        quote = _signal_time_quote(prediction, odds)
        outcome = PredictionOutcome(
            prediction=prediction,
            actual_outcome=_actual_outcome(prediction, result),
            signal_time_quote=quote,
            price_unavailable=quote is None,
        )
        outcomes.append(outcome)

    brier, log_loss = _metric_values(outcomes)
    curve = _calibration_curve(outcomes, bins)
    available = sum(1 for outcome in outcomes if not outcome.price_unavailable)
    unavailable = len(outcomes) - available

    return EvaluationResult(
        predictions=tuple(outcomes),
        brier_score=brier,
        log_loss=log_loss,
        calibration_curve=curve,
        price_available_count=available,
        price_unavailable_count=unavailable,
    )

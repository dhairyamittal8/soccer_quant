"""Portfolio risk metrics: Sharpe Ratio, Sortino Ratio, Maximum Drawdown,
Value at Risk, and Conditional Value at Risk. `docs/ROADMAP.md` M12 /
`docs/ARCHITECTURE.md` §7: "portfolio-level Sharpe, Sortino, maximum
drawdown, VaR, and CVaR." Exactly these five; nothing this module's own
name does not cover.

Builds directly on Commits 1 and 2 rather than inventing a new notion of
"a bet's return" or "a bankroll's trajectory": `returns_from_settled_bets`
and `equity_curve_from_settled_bets` read only `pricing.settlement
.SettledBet.profit`/`.stake` -- the exact fields Commit 1's staking
policies and Commit 2's simulator already produce and consume -- and
`returns_from_bankroll_paths` reads `risk.simulation.BankrollPath
.final_bankroll` directly from a `MonteCarloResult`. None of the four
adapters below re-settles a bet or re-derives a price; they extract
already-computed fields into the plain `float`/`Decimal` sequences the
five metric functions operate on.

**Two distinct return series feed these metrics, on purpose:**

- **Realized per-bet returns** (`returns_from_settled_bets`): one ROI
  (`profit / stake`) per bet actually settled, in order. This is what
  Sharpe/Sortino/VaR/CVaR describe when reporting on a single completed
  backtest or track record.
- **Simulated per-path returns** (`returns_from_bankroll_paths`): one
  overall ROI per Monte Carlo path from Commit 2
  (`(final_bankroll - initial_bankroll) / initial_bankroll`). This is what
  the same four metrics describe when reporting on the *distribution* Risk
  of Ruin's own simulation already produced, rather than one realized
  history.

Maximum Drawdown is different in kind from the other four: it needs a
*cumulative* equity curve, not a return series, because it is a statement
about peak-to-trough decline over time, not about the dispersion of
individual returns. `equity_curve_from_settled_bets` builds one from
realized bets; `risk.simulation.BankrollPath.bankroll_history` already is
one for a simulated or replayed path -- `maximum_drawdown` accepts either
directly, no adapter needed.

**Conventions, each a specific, citable choice rather than an arbitrary
one:**

- **Sharpe Ratio** (Sharpe 1966): `(mean(returns) - risk_free_rate) /
  stdev(returns)`, using the *sample* standard deviation
  (`statistics.stdev`, Bessel-corrected) since these are treated as a
  sample of a bet-generating process, not its entire population. Requires
  at least two returns -- a standard deviation of one observation is
  undefined, not zero.
- **Sortino Ratio** (Sortino & van der Meer 1991): like Sharpe, but the
  denominator is *downside deviation* -- the root-mean-square of
  shortfalls below `target_return` only, over *all* `N` observations (not
  just the shortfalls), which is the standard Sortino convention: a return
  that clears the target contributes a deviation of exactly zero, it is
  not excluded from `N`. A portfolio with no downside at all has an
  undefined ratio in the classical formula (division by zero); this module
  returns `+inf` for a non-negative mean excess return with zero downside
  deviation (no risk taken, nothing but upside) rather than raising, since
  that is a real and useful answer, not an error condition.
- **Maximum Drawdown**: `max((peak_so_far - value) / peak_so_far)` over
  the equity curve, the fraction lost from the highest point reached so
  far to the lowest point reached after it. Always in `[0, 1]` given a
  positive starting value, since every value in a `BankrollPath`/
  `equity_curve_from_settled_bets` curve is non-negative by construction
  (`risk.staking`'s own positive-bankroll invariant).
- **VaR / CVaR** at confidence level `alpha` (default 0.95): `VaR_alpha` is
  the loss magnitude such that returns are worse than it only `1 - alpha`
  of the time -- the negated `(1 - alpha)`-quantile of the return
  distribution, via linear interpolation between order statistics (the
  same method `numpy.percentile`'s default and Excel's `PERCENTILE.INC`
  use, chosen so this module's numbers are checkable against either).
  `CVaR_alpha` (expected shortfall, Rockafellar & Uryasev 2000) is the
  mean of the returns at or beyond that quantile -- the average loss
  *given* that the VaR threshold was breached, which is what makes CVaR a
  coherent risk measure where VaR alone is not (it ignores how bad the
  tail beyond the threshold actually is).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from soccer_quant.core.exceptions import DomainError
from soccer_quant.pricing.settlement import SettledBet
from soccer_quant.risk.simulation import BankrollPath

_ZERO = Decimal("0")


def _require_confidence(confidence: float) -> None:
    if not (0.0 < confidence < 1.0):
        raise DomainError(f"confidence must be in (0, 1), got {confidence}")


def _require_min_length(values: Sequence[object], minimum: int, *, label: str) -> None:
    if len(values) < minimum:
        raise DomainError(f"{label} needs at least {minimum} values, got {len(values)}")


def sharpe_ratio(returns: Sequence[float], *, risk_free_rate: float = 0.0) -> float:
    """`(mean(returns) - risk_free_rate) / sample_stdev(returns)`.

    Raises:
        DomainError: If fewer than two returns are given.
    """
    _require_min_length(returns, 2, label="returns")
    excess = [r - risk_free_rate for r in returns]
    return statistics.fmean(excess) / statistics.stdev(excess)


def sortino_ratio(returns: Sequence[float], *, target_return: float = 0.0) -> float:
    """`(mean(returns) - target_return) / downside_deviation(returns)`.

    Downside deviation is the root-mean-square shortfall below
    `target_return`, over every return (a return clearing the target
    contributes zero, per the standard Sortino convention).

    Returns:
        `+inf` if there is no downside at all (every return at or above
        `target_return`), since the classical ratio is undefined
        (division by zero) rather than meaningfully large in that case.

    Raises:
        DomainError: If fewer than two returns are given.
    """
    _require_min_length(returns, 2, label="returns")
    mean_excess = statistics.fmean(returns) - target_return
    downside = [min(0.0, r - target_return) for r in returns]
    downside_deviation = math.sqrt(statistics.fmean(d * d for d in downside))
    if downside_deviation == 0.0:
        return math.inf
    return mean_excess / downside_deviation


def maximum_drawdown(equity_curve: Sequence[Decimal]) -> float:
    """The largest peak-to-trough fractional decline in `equity_curve`.

    A value of exactly zero is allowed and meaningful -- `risk.simulation`'s
    own ruin threshold defaults to zero, and a fully ruined
    `BankrollPath.bankroll_history` (100% drawdown) is exactly the case
    this function most needs to report correctly, not reject.

    Args:
        equity_curve: A bankroll/equity value per step, in time order --
            `risk.simulation.BankrollPath.bankroll_history` or
            `equity_curve_from_settled_bets`'s own output.

    Raises:
        DomainError: If `equity_curve` is empty, its first value is not
            positive (every peak is bounded below by the starting value, so
            a non-positive start makes "fraction lost from peak" undefined
            from the first step), or any later value is negative (never
            possible from a real bankroll -- `risk.staking`'s own
            positive-bankroll invariant -- so a negative one signals bad
            input, not a legitimate drawdown).
    """
    _require_min_length(equity_curve, 1, label="equity_curve")
    if equity_curve[0] <= _ZERO:
        raise DomainError(f"equity_curve must start from a positive value, got {equity_curve[0]}")
    if any(value < _ZERO for value in equity_curve):
        raise DomainError("equity_curve values must not be negative")

    peak = equity_curve[0]
    worst = 0.0
    for value in equity_curve:
        peak = max(peak, value)
        drawdown = float((peak - value) / peak)
        worst = max(worst, drawdown)
    return worst


def _var_threshold(returns: Sequence[float], confidence: float) -> float:
    _require_confidence(confidence)
    _require_min_length(returns, 1, label="returns")
    ordered = sorted(returns)
    return _percentile(ordered, 1.0 - confidence)


def value_at_risk(returns: Sequence[float], *, confidence: float = 0.95) -> float:
    """The loss magnitude exceeded only `1 - confidence` of the time --
    the negated `(1 - confidence)`-quantile of `returns`.

    Raises:
        DomainError: If `confidence` is not in `(0, 1)`, or `returns` is
            empty.
    """
    return -_var_threshold(returns, confidence)


def conditional_value_at_risk(returns: Sequence[float], *, confidence: float = 0.95) -> float:
    """The mean loss *given* that the `value_at_risk` threshold is
    breached -- the average of every return at or beyond it.

    Raises:
        DomainError: If `confidence` is not in `(0, 1)`, or `returns` is
            empty.
    """
    threshold = _var_threshold(returns, confidence)
    ordered = sorted(returns)
    # `threshold` is `_percentile`'s own interpolation between two order
    # statistics of `ordered`, so it is always >= ordered[0] -- the tail
    # below can never come up empty (`ordered[0]` itself always qualifies).
    tail = [r for r in ordered if r <= threshold]
    return -statistics.fmean(tail)


def _percentile(ordered: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile of an already-sorted sequence, for
    `q` in `[0, 1]` -- the same method `numpy.percentile`'s default
    (`linear`) and Excel's `PERCENTILE.INC` use.
    """
    n = len(ordered)
    if n == 1:
        return ordered[0]
    position = q * (n - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[int(position)]
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def returns_from_settled_bets(settled: Sequence[SettledBet]) -> tuple[float, ...]:
    """One ROI (`profit / stake`) per settled bet, in order -- the realized
    per-bet return series `sharpe_ratio`/`sortino_ratio`/`value_at_risk`/
    `conditional_value_at_risk` describe for a completed backtest."""
    return tuple(float(bet.profit / bet.stake) for bet in settled)


def equity_curve_from_settled_bets(
    settled: Sequence[SettledBet], *, initial_bankroll: Decimal
) -> tuple[Decimal, ...]:
    """The realized bankroll after each settled bet, starting from
    `initial_bankroll` -- the same shape as `risk.simulation.BankrollPath
    .bankroll_history`, built from each bet's actual `.profit` rather than
    a policy's proposed stake (`settled` already carries what was really
    staked and won or lost).
    """
    curve = [initial_bankroll]
    bankroll = initial_bankroll
    for bet in settled:
        bankroll = bankroll + bet.profit
        curve.append(bankroll)
    return tuple(curve)


def returns_from_bankroll_paths(
    paths: Sequence[BankrollPath], *, initial_bankroll: Decimal
) -> tuple[float, ...]:
    """One overall ROI per simulated path -- `(final_bankroll -
    initial_bankroll) / initial_bankroll` -- the simulated per-path return
    series the same four metrics describe for a `risk.simulation
    .MonteCarloResult` rather than one realized backtest."""
    return tuple(
        float((path.final_bankroll - initial_bankroll) / initial_bankroll) for path in paths
    )


@dataclass(frozen=True, slots=True)
class PortfolioRiskMetrics:
    """All five ROADMAP-named portfolio metrics for one realized bet
    sequence, computed together since they are always reported together
    (ARCHITECTURE.md §7: "portfolio-level Sharpe, Sortino, maximum
    drawdown, VaR, and CVaR")."""

    sharpe_ratio: float
    sortino_ratio: float
    maximum_drawdown: float
    value_at_risk: float
    conditional_value_at_risk: float


def portfolio_risk_metrics(
    settled: Sequence[SettledBet],
    *,
    initial_bankroll: Decimal,
    confidence: float = 0.95,
    risk_free_rate: float = 0.0,
    target_return: float = 0.0,
) -> PortfolioRiskMetrics:
    """All five portfolio metrics for a real, already-settled bet sequence
    -- e.g. `pricing.settlement.SettlementSummary.settled`, reused directly.

    Raises:
        DomainError: If `settled` has fewer than two bets (Sharpe/Sortino's
            own requirement), or `confidence` is not in `(0, 1)`.
    """
    returns = returns_from_settled_bets(settled)
    curve = equity_curve_from_settled_bets(settled, initial_bankroll=initial_bankroll)
    return PortfolioRiskMetrics(
        sharpe_ratio=sharpe_ratio(returns, risk_free_rate=risk_free_rate),
        sortino_ratio=sortino_ratio(returns, target_return=target_return),
        maximum_drawdown=maximum_drawdown(curve),
        value_at_risk=value_at_risk(returns, confidence=confidence),
        conditional_value_at_risk=conditional_value_at_risk(returns, confidence=confidence),
    )

"""The Poisson probability mass function, shared by every goal-count model.

`models.poisson.model` only ever needs expected goals (λ); it is
`models.dixon_coles` (fitting a likelihood over observed scorelines) and the
probability-matrix construction in a later M6 commit that need the
probability of a specific goal count, so this is factored out rather than
living in either. Pure stdlib math — no numpy/scipy dependency for what is,
per team-match, a handful of scalar evaluations.
"""

from __future__ import annotations

from math import exp, lgamma, log

from soccer_quant.core.exceptions import DomainError


def poisson_pmf(k: int, lam: float) -> float:
    """P(X = k) for X ~ Poisson(λ).

    Args:
        k: A non-negative goal count.
        lam: The Poisson rate (λ ≥ 0). λ = 0 is valid — it is a degenerate
            distribution certain to produce zero.

    Returns:
        The probability mass at `k`. 0.0 for any `k < 0`, since a goal count
        cannot be negative.

    Raises:
        DomainError: If `lam` is negative — not a valid Poisson rate.
    """
    if lam < 0:
        raise DomainError(f"Poisson rate must be non-negative, got {lam}")
    if k < 0:
        return 0.0
    if lam == 0:
        return 1.0 if k == 0 else 0.0
    return exp(poisson_log_pmf(k, lam))


def poisson_log_pmf(k: int, lam: float) -> float:
    """log P(X = k) for X ~ Poisson(λ), λ > 0.

    Computed via `lgamma` rather than `k! ` directly, so it stays numerically
    stable for the goal counts (and, in `dixon_coles`'s summed
    log-likelihood, the λ values) this system ever encounters — `k!` itself
    would overflow a `float` well before `k` reaches values relevant here,
    but the log-gamma form never needs to represent it.

    Args:
        k: A non-negative goal count.
        lam: The Poisson rate. Must be strictly positive; `poisson_pmf`
            handles λ = 0 as a special case before ever calling this.

    Raises:
        DomainError: If `lam` is not strictly positive.
    """
    if lam <= 0:
        raise DomainError(f"Poisson rate must be positive for a log-pmf, got {lam}")
    if k < 0:
        raise DomainError(f"goal count must be non-negative, got {k}")
    return k * log(lam) - lam - lgamma(k + 1)

"""Tests for soccer_quant.models.ensemble.log_pool."""

from __future__ import annotations

import numpy as np
import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.models.ensemble import EnsembleObservation, log_pool
from soccer_quant.models.ensemble.log_pool import (
    LogPoolParameters,
    _neg_log_likelihood_and_gradient,
)
from soccer_quant.models.match_winner_probabilities import MatchWinnerProbabilities

_SELECTIONS = (MatchWinnerSelection.HOME, MatchWinnerSelection.DRAW, MatchWinnerSelection.AWAY)


def _triple(p: np.ndarray) -> MatchWinnerProbabilities:
    return MatchWinnerProbabilities(home=float(p[0]), draw=float(p[1]), away=float(p[2]))


def _observations(n: int, seed: int) -> list[EnsembleObservation]:
    """Outcomes drawn from a 'sharp' source; a 'noisy' source is the sharp
    one blurred toward uniform."""
    rng = np.random.default_rng(seed)
    observations = []
    for _ in range(n):
        sharp = rng.dirichlet([4.0, 2.5, 3.0])
        noisy = 0.5 * sharp + 0.5 * np.full(3, 1 / 3)
        actual = _SELECTIONS[int(rng.choice(3, p=sharp))]
        observations.append(
            EnsembleObservation(
                by_source={"sharp": _triple(sharp), "noisy": _triple(noisy)}, actual=actual
            )
        )
    return observations


class TestLogPool:
    def test_identity_weights_reproduce_a_single_source_exactly(self) -> None:
        params = LogPoolParameters(
            source_names=("a", "b"), weights={"a": 1.0, "b": 0.0}, intercepts=(0.0, 0.0, 0.0)
        )
        source = MatchWinnerProbabilities(home=0.52, draw=0.27, away=0.21)
        out = params.predict({"a": source, "b": MatchWinnerProbabilities(0.1, 0.1, 0.8)})
        assert (out.home, out.draw, out.away) == pytest.approx((0.52, 0.27, 0.21))

    def test_fit_learns_to_trust_the_sharp_source(self) -> None:
        params = log_pool.fit(_observations(20000, seed=3))
        assert params.weights["sharp"] == pytest.approx(1.0, abs=0.15)
        assert abs(params.weights["noisy"]) < 0.25
        assert max(abs(b) for b in params.intercepts) < 0.1

    def test_gradient_matches_finite_differences(self) -> None:
        rng = np.random.default_rng(0)
        logs = np.log(rng.dirichlet([2, 2, 2], size=(50, 3)))
        actual = rng.integers(0, 3, 50)
        theta = rng.normal(size=5)
        _, gradient = _neg_log_likelihood_and_gradient(theta, logs, actual)
        step = 1e-6
        numeric = [
            (
                _neg_log_likelihood_and_gradient(theta + step * e, logs, actual)[0]
                - _neg_log_likelihood_and_gradient(theta - step * e, logs, actual)[0]
            )
            / (2 * step)
            for e in np.eye(5)
        ]
        np.testing.assert_allclose(gradient, numeric, rtol=1e-5, atol=1e-5)

    def test_rejects_empty_and_mismatched_sources(self) -> None:
        with pytest.raises(DomainError):
            log_pool.fit([])
        obs = _observations(2, seed=1)
        bad = EnsembleObservation(
            by_source={"sharp": obs[0].by_source["sharp"]}, actual=obs[0].actual
        )
        with pytest.raises(DomainError):
            log_pool.fit([obs[0], bad])
        params = log_pool.fit(obs)
        with pytest.raises(DomainError):
            params.predict({"sharp": obs[0].by_source["sharp"]})

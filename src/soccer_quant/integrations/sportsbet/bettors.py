"""sports-betting bettors as ArbForge walk-forward `Predictor`s.

Each predictor refits a **fresh** sports-betting bettor at the start of every
test season, on history strictly before that season (as `LightGBMModel`
does). It then returns the bettor's normalized (home, draw, away)
probabilities. Those probabilities go through ArbForge's walk-forward
metrics, betting replay, and trust gate (CLAUDE.md rule 3) like any in-house
model. sports-betting's own `bet()`/`backtest()` money management is not
used, so sizing stays 0.25 Kelly capped at 5%.

Only `sportsbet.evaluation` is imported. `sportsbet.execution` is banned
(ADR-0016), and so is loading pickled bettors.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import pandas as pd
from sklearn.compose import make_column_transformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.multioutput import MultiOutputClassifier
from sklearn.pipeline import make_pipeline
from sportsbet.evaluation import ClassifierBettor, OddsComparisonBettor

from soccer_quant.arbforge.models.features import FEATURE_NAMES, pre_match_features
from soccer_quant.arbforge.models.history import HistoricalMatch
from soccer_quant.arbforge.models.walkforward import Predictor, Probs
from soccer_quant.integrations.sportsbet.data import DEFAULT_ODDS_TYPE, MARKETS_1X2, to_frames

BettorFactory = Callable[[], Any]


def odds_comparison_bettor() -> Any:
    """Consensus of the average soft-book price. `alpha=0`, because
    alpha is sports-betting's own betting threshold, and ArbForge applies
    its own `min_ev` in the replay instead."""
    return OddsComparisonBettor(
        odds_types=[DEFAULT_ODDS_TYPE], alpha=0.0, betting_markets=list(MARKETS_1X2)
    )


def classifier_bettor() -> Any:
    """Logistic regression on ArbForge's as-of numeric features (team names
    are dropped, so the model can't memorize clubs across seasons)."""
    pipeline = make_pipeline(
        make_column_transformer(("passthrough", list(FEATURE_NAMES)), remainder="drop"),
        SimpleImputer(),
        MultiOutputClassifier(LogisticRegression(max_iter=1000)),
    )
    return ClassifierBettor(pipeline, betting_markets=list(MARKETS_1X2))


@dataclass
class SportsbetPredictor:
    """Adapter from a sports-betting bettor to `walkforward.Predictor`."""

    name: str
    factory: BettorFactory
    all_matches: Sequence[HistoricalMatch]
    min_train_rows: int = 200
    _features: dict[str, dict[str, float]] = field(init=False, default_factory=dict)
    _fitted: tuple[int, Any] | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self._features = pre_match_features(self.all_matches)

    def predict(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Probs | None]:
        if not targets:
            return []
        season = min(t.season for t in targets)
        if self._fitted is None or self._fitted[0] != season:
            train = [m for m in history if m.season < season]
            if len(train) < self.min_train_rows:
                return [None for _ in targets]
            x, y, o = to_frames(train, self._features)
            bettor = self.factory()
            bettor.fit(x, y, o)
            self._fitted = (season, bettor)
        bettor = self._fitted[1]
        x, _, o = to_frames(targets, self._features)
        if getattr(type(bettor), "_APPEND_ODDS", False):
            x = pd.concat([x, o], axis=1)
        proba = bettor.predict_proba(x)
        markets = [str(mk) for mk in bettor.betting_markets_]
        cols = [markets.index(mk) for mk in MARKETS_1X2]
        out: list[Probs | None] = []
        for row in proba:
            h, d, a = (float(row[c]) for c in cols)
            total = h + d + a
            out.append(None if not total > 0 else (h / total, d / total, a / total))
        return out


FACTORIES: dict[str, BettorFactory] = {
    "sportsbet_odds_comparison": odds_comparison_bettor,
    "sportsbet_classifier": classifier_bettor,
}


def predictor_factories(
    all_matches: Sequence[HistoricalMatch],
) -> dict[str, Callable[[], Predictor]]:
    """Name to zero-arg factory, in the shape `default_predictors` accepts."""

    def make(name: str, factory: BettorFactory) -> Callable[[], Predictor]:
        return lambda: SportsbetPredictor(name, factory, all_matches)

    return {name: make(name, factory) for name, factory in FACTORIES.items()}

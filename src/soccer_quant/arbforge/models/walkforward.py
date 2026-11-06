"""Leakage-safe walk-forward evaluation of 1X2 models.

Protocol (the `validation-design` skill's season walk-forward):

- Folds are seasons. Test season S trains only on seasons before S, and the
  first `min_train_seasons` seasons are training-only history.
- Within a test season, predictions are made in **weekly blocks**. Every
  predictor sees only matches with `kickoff < block_start`, and the runner
  asserts `max(history.kickoff) < min(block.kickoff)` before every call. A
  model can therefore use results from earlier in the test season, exactly
  as it could live, but never anything from the block it predicts or later.
- Every model is scored on the **same rows**: matches where all requested
  predictors returned a probability (the market baseline needs Pinnacle
  pre-closing odds). Excluded rows are counted, not hidden.

Predictors return `(p_home, p_draw, p_away)` triples, or None when they can't
price a match.
"""

from __future__ import annotations

import bisect
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from soccer_quant.arbforge.models.elo import EloConfig, pre_match_elo_diffs
from soccer_quant.arbforge.models.features import FEATURE_NAMES, pre_match_features
from soccer_quant.arbforge.models.history import SHARP_BOOK, HistoricalMatch
from soccer_quant.arbforge.scanner.ev import shin_devig
from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.data.feature_store.features.league_history import LeagueMatch
from soccer_quant.models import elo_baseline, scoreline_matrix
from soccer_quant.models.dixon_coles import model as dixon_coles
from soccer_quant.models.gbm import model as gbm
from soccer_quant.models.gbm.dataset import TrainingFrame, TrainingRow
from soccer_quant.models.poisson import model as poisson

Probs = tuple[float, float, float]
Lambdas = tuple[float, float, float]
"""(lambda_home, lambda_away, rho)."""
_SELECTIONS = (MatchWinnerSelection.HOME, MatchWinnerSelection.DRAW, MatchWinnerSelection.AWAY)


class Predictor(Protocol):
    name: str

    def predict(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Probs | None]: ...


# --------------------------------------------------------------------------- baselines


@dataclass
class ConstantBaseline:
    """Training-history H/D/A frequencies: the naive Tier-A baseline."""

    name: str = "constant"

    def predict(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Probs | None]:
        counts = Counter(m.outcome_index for m in history)
        n = sum(counts.values())
        if n == 0:
            return [None for _ in targets]
        p: Probs = (counts[0] / n, counts[1] / n, counts[2] / n)
        return [p for _ in targets]


@dataclass
class MarketBaseline:
    """Pinnacle pre-closing 1X2, Shin-devigged. This is what the market
    already knows. Beating it is the real bar for a betting model."""

    name: str = "market"

    def predict(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Probs | None]:
        del history
        out: list[Probs | None] = []
        for m in targets:
            prices = m.pre_1x2.get(SHARP_BOOK)
            if prices is None:
                out.append(None)
                continue
            h, d, a = shin_devig(prices)
            out.append((h, d, a))
        return out


# --------------------------------------------------------------------------- models


@dataclass
class EloModel:
    """Sequential as-of Elo, mapped to 1X2 by the repo's ordinal logit
    (`models.elo_baseline`), which is refit on history only for every block."""

    all_matches: Sequence[HistoricalMatch]
    config: EloConfig = field(default_factory=EloConfig)
    name: str = "elo"
    _diffs: dict[str, float] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        diffs = pre_match_elo_diffs(self.all_matches, self.config)
        self._diffs = {m.match_id: d for m, d in zip(self.all_matches, diffs, strict=True)}

    def predict(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Probs | None]:
        if len(history) < 50:
            return [None for _ in targets]
        params = elo_baseline.fit(
            [(self._diffs[m.match_id], _SELECTIONS[m.outcome_index]) for m in history]
        )
        out: list[Probs | None] = []
        for m in targets:
            p = params.predict(self._diffs[m.match_id])
            out.append((p.home, p.draw, p.away))
        return out


def _league_window(
    history: Sequence[HistoricalMatch], league: str, start: datetime
) -> list[LeagueMatch]:
    return [
        LeagueMatch(
            fixture_id=CanonicalId(m.match_id),
            home_team_id=CanonicalId(f"{m.league}:{m.home}"),
            away_team_id=CanonicalId(f"{m.league}:{m.away}"),
            home_goals=m.home_goals,
            away_goals=m.away_goals,
            kickoff_utc=m.kickoff,
        )
        for m in history
        if m.league == league and m.kickoff >= start
    ]


def _probs_from_lambdas(lh: float, la: float, rho: float = 0.0) -> Probs:
    grid = scoreline_matrix.build(lh, la, rho=rho)
    return (grid.home_win_probability, grid.draw_probability, grid.away_win_probability)


@dataclass
class PoissonModel:
    """The repo's independent Poisson (`models.poisson`), fit per league on
    the trailing `window` of history before each block."""

    window: timedelta = timedelta(days=365)
    name: str = "poisson"

    def lambdas(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Lambdas | None]:
        """(lambda_home, lambda_away, rho=0) per target, fit as-of the block."""
        if not targets:
            return []
        start = min(t.kickoff for t in targets) - self.window
        fitted: dict[str, poisson.PoissonModel | None] = {}
        out: list[Lambdas | None] = []
        for m in targets:
            if m.league not in fitted:
                window = _league_window(history, m.league, start)
                fitted[m.league] = poisson.fit(window) if len(window) >= 100 else None
            model = fitted[m.league]
            if model is None:
                out.append(None)
                continue
            lh, la = model.expected_goals(
                CanonicalId(f"{m.league}:{m.home}"), CanonicalId(f"{m.league}:{m.away}")
            )
            out.append((lh, la, 0.0))
        return out

    def predict(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Probs | None]:
        return [
            None if x is None else _probs_from_lambdas(*x) for x in self.lambdas(history, targets)
        ]


@dataclass
class DixonColesModel:
    """The repo's time-decayed Dixon-Coles (`models.dixon_coles`). Refit per
    league at most every `refit_every`, always on history before the block
    being predicted, because the MLE is the expensive step."""

    window: timedelta = timedelta(days=365)
    refit_every: timedelta = timedelta(days=28)
    name: str = "dixon_coles"
    _cache: dict[str, tuple[datetime, dixon_coles.DixonColesParameters | None]] = field(
        init=False, default_factory=dict
    )

    def lambdas(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Lambdas | None]:
        """(lambda_home, lambda_away, rho) per target, from params fit as-of the block."""
        if not targets:
            return []
        block_start = min(t.kickoff for t in targets)
        out: list[Lambdas | None] = []
        for m in targets:
            cached = self._cache.get(m.league)
            if cached is None or block_start - cached[0] >= self.refit_every:
                window = _league_window(history, m.league, block_start - self.window)
                params = (
                    dixon_coles.fit(window, decay_reference=block_start)
                    if len(window) >= 100
                    else None
                )
                self._cache[m.league] = (block_start, params)
            params = self._cache[m.league][1]
            if params is None:
                out.append(None)
                continue
            lh, la = params.expected_goals(
                CanonicalId(f"{m.league}:{m.home}"), CanonicalId(f"{m.league}:{m.away}")
            )
            out.append((lh, la, params.rho))
        return out

    def predict(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Probs | None]:
        return [
            None if x is None else _probs_from_lambdas(*x) for x in self.lambdas(history, targets)
        ]


@dataclass
class LightGBMModel:
    """The repo's LightGBM Match Winner classifier (`models.gbm`) on as-of
    form and Elo features (`features.pre_match_features`). It is retrained
    only when a new season starts, on all prior history, which keeps
    tree-fitting cost bounded while staying as-of."""

    all_matches: Sequence[HistoricalMatch]
    num_boost_round: int = 150
    num_leaves: int = 7
    learning_rate: float = 0.03
    min_data_in_leaf: int = 50
    """Deliberately conservative: a few thousand rows of form features
    overfit LightGBM's defaults badly (worse than the constant baseline in
    the synthetic smoke run)."""
    name: str = "lightgbm"
    _features: dict[str, dict[str, float]] = field(init=False, default_factory=dict)
    _model: tuple[int, gbm.LightGBMMatchWinnerModel] | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self._features = pre_match_features(self.all_matches)

    def predict(
        self, history: Sequence[HistoricalMatch], targets: Sequence[HistoricalMatch]
    ) -> list[Probs | None]:
        if not targets:
            return []
        season = min(t.season for t in targets)
        if self._model is None or self._model[0] != season:
            train = [m for m in history if m.season < season]
            if len(train) < 200:
                return [None for _ in targets]
            frame = TrainingFrame(
                as_of=min(t.kickoff for t in targets),
                feature_names=FEATURE_NAMES,
                rows=tuple(
                    TrainingRow(
                        fixture_id=CanonicalId(m.match_id),
                        features=self._features[m.match_id],
                        label=_SELECTIONS[m.outcome_index],
                    )
                    for m in train
                ),
            )
            self._model = (
                season,
                gbm.fit(
                    frame,
                    num_boost_round=self.num_boost_round,
                    num_leaves=self.num_leaves,
                    learning_rate=self.learning_rate,
                    min_data_in_leaf=self.min_data_in_leaf,
                ),
            )
        model = self._model[1]
        out: list[Probs | None] = []
        for m in targets:
            p = model.predict(self._features[m.match_id])
            out.append((p.home, p.draw, p.away))
        return out


# --------------------------------------------------------------------------- runner


@dataclass(frozen=True, slots=True)
class EvalRow:
    match: HistoricalMatch
    fold: int
    """The test season."""
    probs: Mapping[str, Probs]


@dataclass(slots=True)
class WalkForwardResult:
    rows: list[EvalRow] = field(default_factory=list)
    folds: list[int] = field(default_factory=list)
    excluded_rows: int = 0
    """Test matches dropped because at least one model couldn't price them."""
    model_names: tuple[str, ...] = ()


def season_folds(matches: Sequence[HistoricalMatch], min_train_seasons: int) -> list[int]:
    seasons = sorted({m.season for m in matches})
    if len(seasons) <= min_train_seasons:
        raise ValueError(
            f"need more than {min_train_seasons} seasons for a test fold, have {seasons}"
        )
    return seasons[min_train_seasons:]


def weekly_blocks(test: Sequence[HistoricalMatch]) -> list[list[HistoricalMatch]]:
    if not test:
        return []
    blocks: list[list[HistoricalMatch]] = []
    start = test[0].kickoff
    current: list[HistoricalMatch] = []
    for m in test:
        if m.kickoff - start >= timedelta(days=7):
            blocks.append(current)
            current, start = [], m.kickoff
        current.append(m)
    blocks.append(current)
    return blocks


def run_walk_forward(
    matches: Sequence[HistoricalMatch],
    predictors: Sequence[Predictor],
    *,
    min_train_seasons: int = 2,
    on_block: Callable[[int, int], None] | None = None,
) -> WalkForwardResult:
    ordered = sorted(matches, key=lambda m: (m.kickoff, m.match_id))
    kickoffs = [m.kickoff for m in ordered]
    result = WalkForwardResult(model_names=tuple(p.name for p in predictors))
    result.folds = season_folds(ordered, min_train_seasons)
    for season in result.folds:
        test = [m for m in ordered if m.season == season]
        prior = [m for m in ordered if m.season < season]
        if prior and max(m.kickoff for m in prior) >= test[0].kickoff:
            raise AssertionError(f"season {season} overlaps its training seasons in time")
        for i, block in enumerate(weekly_blocks(test)):
            cut = bisect.bisect_left(kickoffs, block[0].kickoff)
            history = ordered[:cut]
            if history and history[-1].kickoff >= block[0].kickoff:
                raise AssertionError("leakage: history reaches into the predicted block")
            per_model = {p.name: p.predict(history, block) for p in predictors}
            for j, m in enumerate(block):
                probs = {name: preds[j] for name, preds in per_model.items()}
                if any(v is None for v in probs.values()):
                    result.excluded_rows += 1
                    continue
                result.rows.append(
                    EvalRow(
                        match=m,
                        fold=season,
                        probs={k: v for k, v in probs.items() if v is not None},
                    )
                )
            if on_block:
                on_block(season, i)
    return result


def market_probs(
    match: HistoricalMatch, book: str = SHARP_BOOK, closing: bool = False
) -> Probs | None:
    source = match.close_1x2 if closing else match.pre_1x2
    prices = source.get(book)
    if prices is None:
        return None
    h, d, a = shin_devig(prices)
    return (h, d, a)


def _tuned_elo(ordered: Sequence[HistoricalMatch]) -> Predictor:
    from soccer_quant.arbforge.models.tuned_elo import TunedEloModel

    return TunedEloModel(ordered)


def default_predictors(
    matches: Sequence[HistoricalMatch],
    names: Sequence[str],
    extra: Mapping[str, Callable[[], Predictor]] | None = None,
) -> list[Predictor]:
    """Instantiate predictors by name. `extra` adds third-party factories,
    for example `integrations.sportsbet.predictor_factories`."""
    ordered = sorted(matches, key=lambda m: (m.kickoff, m.match_id))
    factories: dict[str, Callable[[], Predictor]] = {
        "constant": ConstantBaseline,
        "market": MarketBaseline,
        "elo": lambda: EloModel(ordered),
        "poisson": PoissonModel,
        "dixon_coles": DixonColesModel,
        "lightgbm": lambda: LightGBMModel(ordered),
        "elo_tuned": lambda: _tuned_elo(ordered),
        **(extra or {}),
    }
    from soccer_quant.arbforge.models.blend import BlendModel, CalibratedModel

    wrappers: dict[str, type[BlendModel]] = {"blend_": BlendModel, "calibrated_": CalibratedModel}
    for n in names:
        for prefix, wrapper in wrappers.items():
            base = n.removeprefix(prefix)
            if n.startswith(prefix) and base in factories:

                def make(
                    base: str = base, n: str = n, wrapper: type[BlendModel] = wrapper
                ) -> Predictor:
                    return wrapper(factories[base], n)

                factories[n] = make
    unknown = set(names) - set(factories)
    if unknown:
        raise ValueError(f"unknown models: {sorted(unknown)}")
    return [factories[n]() for n in names]


__all__ = [
    "ConstantBaseline",
    "DixonColesModel",
    "EloModel",
    "EvalRow",
    "LightGBMModel",
    "MarketBaseline",
    "PoissonModel",
    "Predictor",
    "Probs",
    "WalkForwardResult",
    "default_predictors",
    "market_probs",
    "run_walk_forward",
    "season_folds",
    "weekly_blocks",
]

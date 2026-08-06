"""Tests for soccer_quant.pipelines.live_pricing.

The loop composes M11 pricing, M12 staking/risk, and M13 lineage rather
than reimplementing any of them, so what is under test here is the
composition and its guard rails: the book-coherence checks that make
de-vigging meaningful, the live odds cutoff (which is deliberately not
backtest's), the lineage walk, and the decision that non-actionable
recommendations are recorded rather than dropped. Driven against
in-memory fakes written to the real repository/registry/tracker
contracts, the same approach every other suite in this repository uses.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from soccer_quant.core.exceptions import (
    DomainError,
    ExperimentRunError,
    ImmutabilityError,
    ModelRegistryError,
)
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import (
    BothTeamsToScoreRunner,
    BothTeamsToScoreSelection,
    MatchWinnerRunner,
    MatchWinnerSelection,
    Runner,
)
from soccer_quant.core.predictions import Prediction
from soccer_quant.data.schemas.envelope import CanonicalRecord, SourceRef
from soccer_quant.data.schemas.odds import OddsQuote, OddsSide
from soccer_quant.experiment.ports import ExperimentRun, ExperimentStatus
from soccer_quant.pipelines.live_pricing import (
    BetRecommendation,
    latest_quotes,
    recommend,
    resolve_lineage,
)
from soccer_quant.registry.ports import ModelRegistryEntry
from soccer_quant.risk.gate import FixtureCorrelationLimit, Position, RiskGate, RiskLimit
from soccer_quant.risk.staking import FlatStaking, FractionalKelly

AS_OF = datetime(2026, 3, 1, 13, 0, tzinfo=UTC)
MODEL_VERSION = "lightgbm_match_winner-run-1"
BOOKMAKER = "TestBook"
BANKROLL = Decimal("1000")


class InMemoryRecordRepository[RecordT: CanonicalRecord]:
    """A minimal `RecordRepository[RecordT]` fake, matching the same shape
    every other test suite in this repository defines locally."""

    def __init__(self) -> None:
        self._records: list[RecordT] = []

    def add_all(self, records: Iterable[RecordT]) -> int:
        added = list(records)
        self._records.extend(added)
        return len(added)

    def get(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT | None:
        candidates = [
            r
            for r in self._records
            if r.canonical_id == canonical_id and (known_at is None or r.ingested_at <= known_at)
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda r: (r.record_version, r.ingested_at))

    def require(self, canonical_id: CanonicalId, *, known_at: datetime | None = None) -> RecordT:
        record = self.get(canonical_id, known_at=known_at)
        assert record is not None
        return record

    def iter_records(self, *, known_at: datetime | None = None) -> Iterator[RecordT]:
        seen: set[CanonicalId] = set()
        for record in sorted(self._records, key=lambda r: r.ingested_at, reverse=True):
            if known_at is not None and record.ingested_at > known_at:
                continue
            if record.canonical_id in seen:
                continue
            seen.add(record.canonical_id)
            yield record


class InMemoryExperimentTracker:
    """A minimal `ExperimentTracker` fake."""

    def __init__(self) -> None:
        self._runs: dict[str, ExperimentRun] = {}

    def record(self, run: ExperimentRun) -> None:
        existing = self._runs.get(run.run_id)
        if existing is not None and existing != run:
            raise ImmutabilityError(f"experiment run {run.run_id!r} already recorded")
        self._runs[run.run_id] = run

    def get(self, run_id: str) -> ExperimentRun | None:
        return self._runs.get(run_id)

    def require(self, run_id: str) -> ExperimentRun:
        run = self._runs.get(run_id)
        if run is None:
            raise ExperimentRunError(f"no experiment run recorded as {run_id!r}")
        return run

    def iter_runs(self, *, model_family: str | None = None) -> Iterator[ExperimentRun]:
        selected = [
            run
            for run in self._runs.values()
            if model_family is None or run.model_family == model_family
        ]
        yield from sorted(selected, key=lambda run: run.started_at)


class InMemoryModelRegistry:
    """A minimal `ModelRegistry` fake."""

    def __init__(self) -> None:
        self._entries: dict[str, ModelRegistryEntry] = {}

    def register(self, entry: ModelRegistryEntry) -> None:
        existing = self._entries.get(entry.model_version)
        if existing is not None and existing != entry:
            raise ImmutabilityError(f"model_version {entry.model_version!r} already registered")
        self._entries[entry.model_version] = entry

    def get(self, model_version: str) -> ModelRegistryEntry | None:
        return self._entries.get(model_version)

    def require(self, model_version: str) -> ModelRegistryEntry:
        entry = self._entries.get(model_version)
        if entry is None:
            raise ModelRegistryError(f"no model registered as {model_version!r}")
        return entry

    def latest(self, model_family: str) -> ModelRegistryEntry | None:
        candidates = [e for e in self._entries.values() if e.model_family == model_family]
        return max(candidates, key=lambda e: e.registered_at) if candidates else None


def _fixture_id(name: str = "eval-1") -> CanonicalId:
    return derive_canonical_id(EntityType.FIXTURE, name)


def _prediction(
    runner: Runner,
    probability: float,
    *,
    fixture: str = "eval-1",
    model_version: str = MODEL_VERSION,
) -> Prediction:
    return Prediction(
        fixture_id=_fixture_id(fixture),
        runner=runner,
        model_version=model_version,
        prediction_timestamp=AS_OF,
        predicted_probability=probability,
        confidence=1.0,
        feature_set="elo_ratings",
        feature_set_version="v1",
    )


def _match_winner_book(
    home: float = 0.60, draw: float = 0.25, away: float = 0.15
) -> tuple[Prediction, ...]:
    return (
        _prediction(MatchWinnerRunner(selection=MatchWinnerSelection.HOME), home),
        _prediction(MatchWinnerRunner(selection=MatchWinnerSelection.DRAW), draw),
        _prediction(MatchWinnerRunner(selection=MatchWinnerSelection.AWAY), away),
    )


def _quote(
    runner: Runner,
    price: str,
    *,
    fixture: str = "eval-1",
    bookmaker: str = BOOKMAKER,
    observed_at: datetime = AS_OF - timedelta(minutes=5),
    ingested_at: datetime | None = None,
) -> OddsQuote:
    when = ingested_at if ingested_at is not None else observed_at
    return OddsQuote(
        fixture_id=_fixture_id(fixture),
        bookmaker=bookmaker,
        runner=runner,
        side=OddsSide.BACK,
        price=Decimal(price),
        observed_at=observed_at,
        ingested_at=when,
        sources=(
            SourceRef(
                provider_id="test",
                provider_native_id=f"{fixture}-{bookmaker}-{observed_at.isoformat()}",
                retrieved_at=when,
            ),
        ),
    )


def _full_book_quotes(**kwargs: object) -> list[OddsQuote]:
    """A complete, positive-overround Match Winner book."""
    return [
        _quote(MatchWinnerRunner(selection=MatchWinnerSelection.HOME), "1.70", **kwargs),  # type: ignore[arg-type]
        _quote(MatchWinnerRunner(selection=MatchWinnerSelection.DRAW), "3.80", **kwargs),  # type: ignore[arg-type]
        _quote(MatchWinnerRunner(selection=MatchWinnerSelection.AWAY), "6.50", **kwargs),  # type: ignore[arg-type]
    ]


@pytest.fixture
def odds() -> InMemoryRecordRepository[OddsQuote]:
    repo = InMemoryRecordRepository[OddsQuote]()
    repo.add_all(_full_book_quotes())
    return repo


@pytest.fixture
def tracker() -> InMemoryExperimentTracker:
    repo = InMemoryExperimentTracker()
    repo.record(
        ExperimentRun(
            run_id="run-1",
            model_family="lightgbm_match_winner",
            started_at=AS_OF - timedelta(days=1),
            finished_at=AS_OF - timedelta(days=1) + timedelta(minutes=5),
            status=ExperimentStatus.COMPLETED,
            dataset_version_id="gold-2026-02-28",
            feature_set_version="v1",
            config={"num_leaves": 63},
            random_seed=42,
            metrics={"brier_score": 0.19},
        )
    )
    return repo


@pytest.fixture
def registry() -> InMemoryModelRegistry:
    repo = InMemoryModelRegistry()
    repo.register(
        ModelRegistryEntry(
            model_version=MODEL_VERSION,
            model_family="lightgbm_match_winner",
            experiment_run_id="run-1",
            registered_at=AS_OF - timedelta(hours=12),
            artifact_uri="file:///models/run-1.txt",
        )
    )
    return repo


@pytest.fixture
def gate() -> RiskGate:
    return RiskGate(
        rules=(FixtureCorrelationLimit(limit=RiskLimit(max_fixture_exposure_fraction=0.1)),)
    )


def _recommend(
    predictions: tuple[Prediction, ...],
    odds: InMemoryRecordRepository[OddsQuote],
    registry: InMemoryModelRegistry,
    tracker: InMemoryExperimentTracker,
    gate: RiskGate,
    **overrides: object,
) -> tuple[BetRecommendation, ...]:
    kwargs: dict[str, object] = {
        "odds": odds,
        "registry": registry,
        "tracker": tracker,
        "policy": FractionalKelly(fraction=0.25),
        "gate": gate,
        "bankroll": BANKROLL,
        "bookmaker": BOOKMAKER,
        "as_of": AS_OF,
    }
    kwargs.update(overrides)
    return recommend(predictions, **kwargs)  # type: ignore[arg-type]


class TestResolveLineage:
    def test_it_walks_model_version_back_to_the_runs_data_and_seed(
        self, registry: InMemoryModelRegistry, tracker: InMemoryExperimentTracker
    ) -> None:
        lineage = resolve_lineage(MODEL_VERSION, registry=registry, tracker=tracker)

        assert lineage.model_version == MODEL_VERSION
        assert lineage.model_family == "lightgbm_match_winner"
        assert lineage.experiment_run_id == "run-1"
        assert lineage.dataset_version_id == "gold-2026-02-28"
        assert lineage.feature_set_version == "v1"
        assert lineage.random_seed == 42

    def test_an_unregistered_model_fails_loudly(
        self, registry: InMemoryModelRegistry, tracker: InMemoryExperimentTracker
    ) -> None:
        # Pricing live with a model nothing knows the provenance of is
        # exactly what M13 exists to prevent.
        with pytest.raises(ModelRegistryError, match="unknown-model"):
            resolve_lineage("unknown-model", registry=registry, tracker=tracker)

    def test_a_registry_entry_citing_a_missing_run_fails_loudly(
        self, tracker: InMemoryExperimentTracker
    ) -> None:
        registry = InMemoryModelRegistry()
        registry.register(
            ModelRegistryEntry(
                model_version="orphan-v1",
                model_family="lightgbm_match_winner",
                experiment_run_id="never-recorded",
                registered_at=AS_OF,
                artifact_uri="file:///models/orphan.txt",
            )
        )

        with pytest.raises(ExperimentRunError, match="never-recorded"):
            resolve_lineage("orphan-v1", registry=registry, tracker=tracker)


class TestLatestQuotes:
    def test_it_returns_one_quote_per_prediction_in_order(
        self, odds: InMemoryRecordRepository[OddsQuote]
    ) -> None:
        predictions = _match_winner_book()

        quotes = latest_quotes(predictions, odds, bookmaker=BOOKMAKER, as_of=AS_OF)

        assert quotes is not None
        assert [q.runner for q in quotes] == [p.runner for p in predictions]

    def test_the_most_recently_observed_quote_wins(
        self, odds: InMemoryRecordRepository[OddsQuote]
    ) -> None:
        home = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
        odds.add_all([_quote(home, "1.55", observed_at=AS_OF - timedelta(minutes=1))])

        quotes = latest_quotes(_match_winner_book(), odds, bookmaker=BOOKMAKER, as_of=AS_OF)

        assert quotes is not None
        assert quotes[0].price == Decimal("1.55")

    def test_a_quote_observed_exactly_at_the_decision_instant_is_eligible(
        self, odds: InMemoryRecordRepository[OddsQuote]
    ) -> None:
        # Live's rule, deliberately not backtest's: `as_of` is now, and a
        # quote observed this instant is precisely the price a bettor can
        # take. ADR-0010's strict inequality is scoped to Backtest v1.
        home = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
        odds.add_all([_quote(home, "1.44", observed_at=AS_OF)])

        quotes = latest_quotes(_match_winner_book(), odds, bookmaker=BOOKMAKER, as_of=AS_OF)

        assert quotes is not None
        assert quotes[0].price == Decimal("1.44")

    def test_a_quote_not_yet_ingested_at_the_cutoff_is_invisible(
        self, odds: InMemoryRecordRepository[OddsQuote]
    ) -> None:
        # The point-in-time guarantee the live path still carries in full.
        home = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
        odds.add_all(
            [
                _quote(
                    home,
                    "1.20",
                    observed_at=AS_OF - timedelta(minutes=1),
                    ingested_at=AS_OF + timedelta(minutes=1),
                )
            ]
        )

        quotes = latest_quotes(_match_winner_book(), odds, bookmaker=BOOKMAKER, as_of=AS_OF)

        assert quotes is not None
        assert quotes[0].price == Decimal("1.70")

    def test_an_incomplete_book_returns_none(self) -> None:
        # A partial book cannot be de-vigged: its implied probabilities do
        # not sum to the overround the removal step exists to strip.
        repo = InMemoryRecordRepository[OddsQuote]()
        repo.add_all(_full_book_quotes()[:2])

        assert latest_quotes(_match_winner_book(), repo, bookmaker=BOOKMAKER, as_of=AS_OF) is None

    def test_another_bookmakers_prices_do_not_complete_this_book(
        self, odds: InMemoryRecordRepository[OddsQuote]
    ) -> None:
        assert latest_quotes(_match_winner_book(), odds, bookmaker="OtherBook", as_of=AS_OF) is None


class TestRecommendBookCoherence:
    def test_an_empty_prediction_set_raises(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        with pytest.raises(DomainError, match="empty prediction set"):
            _recommend((), odds, registry, tracker, gate)

    def test_two_fixtures_in_one_book_raises(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        predictions = (
            _prediction(MatchWinnerRunner(selection=MatchWinnerSelection.HOME), 0.6),
            _prediction(
                MatchWinnerRunner(selection=MatchWinnerSelection.DRAW), 0.25, fixture="other"
            ),
        )

        with pytest.raises(DomainError, match="one fixture"):
            _recommend(predictions, odds, registry, tracker, gate)

    def test_two_markets_in_one_book_raises(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        # Prices from different markets are not one book and cannot be
        # de-vigged together.
        predictions = (
            _prediction(MatchWinnerRunner(selection=MatchWinnerSelection.HOME), 0.6),
            _prediction(BothTeamsToScoreRunner(selection=BothTeamsToScoreSelection.YES), 0.5),
        )

        with pytest.raises(DomainError, match="one market"):
            _recommend(predictions, odds, registry, tracker, gate)

    def test_two_model_versions_in_one_book_raises(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        predictions = (
            _prediction(MatchWinnerRunner(selection=MatchWinnerSelection.HOME), 0.6),
            _prediction(
                MatchWinnerRunner(selection=MatchWinnerSelection.DRAW),
                0.25,
                model_version="another-model",
            ),
        )

        with pytest.raises(DomainError, match="one model_version"):
            _recommend(predictions, odds, registry, tracker, gate)

    def test_a_duplicated_runner_raises(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        home = MatchWinnerRunner(selection=MatchWinnerSelection.HOME)
        predictions = (_prediction(home, 0.6), _prediction(home, 0.55))

        with pytest.raises(DomainError, match="distinct runner"):
            _recommend(predictions, odds, registry, tracker, gate)


class TestRecommend:
    def test_one_recommendation_per_selection_in_order(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        predictions = _match_winner_book()

        recommendations = _recommend(predictions, odds, registry, tracker, gate)

        assert [r.prediction.runner for r in recommendations] == [p.runner for p in predictions]

    def test_every_recommendation_carries_the_full_lineage(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        recommendations = _recommend(_match_winner_book(), odds, registry, tracker, gate)

        for recommendation in recommendations:
            assert recommendation.lineage.dataset_version_id == "gold-2026-02-28"
            assert recommendation.lineage.experiment_run_id == "run-1"
            assert recommendation.lineage.random_seed == 42

    def test_the_priced_selection_uses_that_bookmakers_own_price(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        recommendations = _recommend(_match_winner_book(), odds, registry, tracker, gate)

        assert recommendations[0].evaluation.price == Decimal("1.70")
        assert recommendations[0].bookmaker == BOOKMAKER

    def test_a_genuine_edge_produces_an_actionable_recommendation(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        # Model says 0.60 home at a price of 1.70 (implied ~0.588 before
        # devig): positive EV, so staking should propose something.
        recommendations = _recommend(_match_winner_book(), odds, registry, tracker, gate)

        home = recommendations[0]
        assert home.evaluation.expected_value > 0
        assert home.is_actionable
        assert home.recommended_stake > Decimal("0")

    def test_a_negative_edge_selection_is_recorded_not_dropped(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        # A loop that silently dropped what it declined to bet could not
        # explain afterwards why it did not bet.
        recommendations = _recommend(_match_winner_book(), odds, registry, tracker, gate)

        away = recommendations[2]
        assert away.evaluation.expected_value < 0
        assert not away.is_actionable
        assert away.recommended_stake == Decimal("0")
        assert len(recommendations) == 3

    def test_decided_at_is_the_decision_instant(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        recommendations = _recommend(_match_winner_book(), odds, registry, tracker, gate)

        assert all(r.decided_at == AS_OF for r in recommendations)

    def test_no_complete_book_yields_no_recommendations(
        self,
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        # A venue simply may not be pricing this market yet: a normal
        # event, the live analogue of backtest's price_unavailable.
        empty = InMemoryRecordRepository[OddsQuote]()

        assert _recommend(_match_winner_book(), empty, registry, tracker, gate) == ()

    def test_the_risk_gate_caps_the_stake_it_disposes(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
    ) -> None:
        # Existing exposure on this fixture leaves only headroom below what
        # staking proposes, so the gate must shrink it -- proving the loop
        # really routes through M12's gate rather than trusting staking.
        tight_gate = RiskGate(
            rules=(FixtureCorrelationLimit(limit=RiskLimit(max_fixture_exposure_fraction=0.02)),)
        )
        positions = (Position(fixture_id=_fixture_id(), staked=Decimal("15")),)

        recommendations = _recommend(
            _match_winner_book(),
            odds,
            registry,
            tracker,
            tight_gate,
            policy=FlatStaking(fraction=Decimal("0.05")),
            positions=positions,
        )

        home = recommendations[0]
        assert home.recommended_stake < home.decision.order.stake
        assert home.decision.reason == "capped by FixtureCorrelationLimit"

    def test_a_full_veto_is_recorded_with_its_reason(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
    ) -> None:
        tight_gate = RiskGate(
            rules=(FixtureCorrelationLimit(limit=RiskLimit(max_fixture_exposure_fraction=0.01)),)
        )
        positions = (Position(fixture_id=_fixture_id(), staked=Decimal("10")),)

        recommendations = _recommend(
            _match_winner_book(),
            odds,
            registry,
            tracker,
            tight_gate,
            policy=FlatStaking(fraction=Decimal("0.05")),
            positions=positions,
        )

        home = recommendations[0]
        assert home.decision.vetoed
        assert not home.is_actionable
        assert home.decision.reason is not None

    def test_devig_method_is_pluggable(
        self,
        odds: InMemoryRecordRepository[OddsQuote],
        registry: InMemoryModelRegistry,
        tracker: InMemoryExperimentTracker,
        gate: RiskGate,
    ) -> None:
        from soccer_quant.pricing.overround import shin_overround_removal

        proportional = _recommend(_match_winner_book(), odds, registry, tracker, gate)
        shin = _recommend(
            _match_winner_book(),
            odds,
            registry,
            tracker,
            gate,
            devig=lambda prices: shin_overround_removal(prices).probabilities,
        )

        # Same raw price either way -- only the de-vigged market view moves.
        assert shin[0].evaluation.price == proportional[0].evaluation.price
        assert shin[0].evaluation.market_probability != pytest.approx(
            proportional[0].evaluation.market_probability
        )

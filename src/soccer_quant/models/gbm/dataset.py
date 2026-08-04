"""The feature engineering pipeline `docs/ROADMAP.md`'s M9 entry names:
one wide, point-in-time-correct training/prediction row per fixture,
assembled from every Feature Store definition that can legitimately be
resolved before kickoff.

LightGBM is the first model in this platform to consume the Feature
Store's engineered output directly, rather than raw match history
(`models.poisson`/`models.dixon_coles`/`models.bayesian` all consume
`LeagueMatch` instead). §5.6 already gives each feature set its own
`FeatureStore.get_features(entity_ids, as_of)` — this module is the join
across several of them into one row per fixture, exactly the role
`data.feature_store.features.match_history`/`league_history` already play
for single-entity-type joins, generalized here to combine multiple
already-point-in-time-correct frames rather than to read Silver directly.
No entity-level point-in-time logic is reimplemented: every value in a
built row passed through some `FeatureStore`'s own `as_of` cutoff before
this module ever saw it, and the one additional lookup this module does
itself -- the outcome label -- is bound to the same cutoff for the same
reason.

**Team-scoped versus fixture-scoped feature sets.** `recent_form`,
`rest_and_scheduling`, `home_away`, `xg_form`, and `player_availability`
are registered against `EntityType.TEAM` (ADR-0009 predates this
distinction mattering to a single row; M4.5/M7 built them per-team because
that is what a team-level join needs). `elo`, `weather_impact`, and
`market_odds` are registered against `EntityType.FIXTURE` directly. A
training row needs both of a fixture's teams' values from every
team-scoped set, so each such set contributes two column groups per row --
`home_team_<feature_name>` and `away_team_<feature_name>` -- while a
fixture-scoped set's columns are used as-is. The prefix names *which side
of the fixture* a value belongs to, not the feature's own semantics: e.g.
`home_away.home_ppg` (a team's historical points-per-game at home,
regardless of which fixture it appears in) becomes `home_team_home_ppg`
when it is the fixture's home side's value and `away_team_home_ppg` when
it is the away side's -- a team's home-venue form is informative context
even when that team is playing away in the fixture being predicted.

**`referee_form` is deliberately excluded.** It is registered against
`EntityType.REFEREE`, keyed by `referee_id` -- and the only source of a
match's `referee_id` in this system is `RefereeMatchStats`
(football-data.co.uk publishes it bundled with the result, after the
match). No provider supplies a pre-match referee assignment. Joining
`referee_form` here would mean resolving `referee_id` from the very
outcome record a genuine pre-match prediction cannot see yet -- a
lookahead leak dressed as a feature, not a shortcut this module takes.
Revisit if a pre-match referee-assignment source is ever added.

**Missing values are `NaN`, not imputed or dropped.** A `FeatureFrame` row
absent for an entity ("nothing computable" per `ports.py`'s own
`get_features` contract) becomes `NaN` in every column that source
contributes, for both team- and fixture-scoped sets. LightGBM has native
support for missing values in its split-finding (it learns which branch a
missing value should default to, per feature, from the training data
itself) -- imputing here would both discard that and bake an imputation
choice into the pipeline that the model is better positioned to learn.

**Schema is declared, not inferred from data.** Each `FeatureSource` pairs
a `FeatureStore` with its own `FeatureDefinition`, so the full column set a
built frame will have is knowable before any row is computed -- the same
reason `build.assemble_feature_frame` takes a `FeatureDefinition` alongside
its transform rather than inferring columns from whatever a first call
happens to return. This is also what makes a fixture with nothing
computable in one entire feature set still produce a row with that
source's columns present as `NaN`, rather than a row with fewer columns
than its neighbours.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.markets import MatchWinnerSelection
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.feature_store.ports import FeatureStore
from soccer_quant.data.feature_store.registry import FeatureDefinition
from soccer_quant.data.schemas.fixture import Fixture, MatchResult
from soccer_quant.data.storage.ports import RecordRepository

_HOME_TEAM_PREFIX = "home_team_"
_AWAY_TEAM_PREFIX = "away_team_"


@dataclass(frozen=True, slots=True)
class FeatureSource:
    """One Feature Store definition paired with the store instance serving
    it -- what `build_training_frame` needs to both retrieve a feature
    set's values and know its full column schema up front.

    `definition.entity_type` determines which side of `build_training_frame`
    this source is used on: `EntityType.TEAM` sources are queried per team
    and contribute prefixed home/away columns; `EntityType.FIXTURE` sources
    are queried per fixture directly. Any other `entity_type` is rejected --
    see `build_training_frame`'s own validation.
    """

    definition: FeatureDefinition
    store: FeatureStore


@dataclass(frozen=True, slots=True)
class TrainingRow:
    """One fixture's assembled predictor columns, plus its Match Winner
    outcome if one is known as of the frame's cutoff.

    `label` is `None` for a fixture with no finished result yet as of
    `as_of` -- not an error: the same call this module exposes for
    assembling training data also assembles a genuine prediction-time row
    for a fixture that has not been played, and that row has every feature
    a finished fixture's would but no outcome to attach.
    """

    fixture_id: CanonicalId
    features: Mapping[str, float]
    label: MatchWinnerSelection | None


@dataclass(frozen=True, slots=True)
class TrainingFrame:
    """The result of one `build_training_frame` call: every requested
    fixture that was itself known as of `as_of`, each as one `TrainingRow`
    sharing the same column schema."""

    as_of: UtcDatetime
    feature_names: tuple[str, ...]
    rows: tuple[TrainingRow, ...]


def _validate_sources(sources: Sequence[FeatureSource], *, expected: EntityType) -> None:
    for source in sources:
        if source.definition.entity_type is not expected:
            raise DomainError(
                f"feature source {source.definition.name!r} is registered against "
                f"{source.definition.entity_type}, not {expected} -- wrong argument "
                "to build_training_frame"
            )


def _numeric(value: object, *, feature_name: str) -> float:
    """Coerce one `FeatureValue` (`float | int | str | bool | None`) to the
    float-or-NaN a training matrix column holds.

    `bool` is checked before `int`/`float` because `bool` is itself an
    `int` subclass in Python -- `isinstance(True, int)` is `True` -- so
    checking `int`/`float` first would silently accept a bool through that
    branch instead of this one, which is only a difference in which branch
    runs today but would become a real bug the moment either branch's
    behaviour diverged.
    """
    if value is None:
        return math.nan
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, int | float):
        return float(value)
    raise DomainError(
        f"feature {feature_name!r} produced a non-numeric value {value!r}; "
        "build_training_frame has no coercion for str features"
    )


def _team_columns(
    sources: Sequence[FeatureSource],
    team_ids: Sequence[CanonicalId],
    *,
    as_of: UtcDatetime,
) -> dict[CanonicalId, dict[str, float]]:
    """`{team_id: {feature_name: value}}` (unprefixed) for every `team_id`,
    across every team-scoped `source` -- a team absent from a source's
    frame (nothing computable) contributes `NaN` for that source's whole
    column group, not a partially missing one.

    Queried once per source regardless of how many fixtures in the frame a
    team appears in, or whether it appears as the home or away side of
    any of them -- `build_training_frame` applies the `home_team_`/
    `away_team_` prefix per fixture from this one shared lookup, rather
    than this function being called twice (once per prefix) against the
    same underlying data.
    """
    columns: dict[CanonicalId, dict[str, float]] = {team_id: {} for team_id in team_ids}
    for source in sources:
        frame = source.store.get_features(team_ids, as_of)
        for team_id in team_ids:
            row = frame.get(team_id)
            for feature_name in source.definition.feature_names:
                value = row.values.get(feature_name) if row is not None else None
                columns[team_id][feature_name] = _numeric(value, feature_name=feature_name)
    return columns


def _fixture_columns(
    sources: Sequence[FeatureSource],
    fixture_ids: Sequence[CanonicalId],
    *,
    as_of: UtcDatetime,
) -> dict[CanonicalId, dict[str, float]]:
    """`{fixture_id: {feature_name: value}}` across every fixture-scoped
    `source`, unprefixed -- mirrors `_team_columns`, without a side to
    disambiguate."""
    columns: dict[CanonicalId, dict[str, float]] = {fixture_id: {} for fixture_id in fixture_ids}
    for source in sources:
        frame = source.store.get_features(fixture_ids, as_of)
        for fixture_id in fixture_ids:
            row = frame.get(fixture_id)
            for feature_name in source.definition.feature_names:
                value = row.values.get(feature_name) if row is not None else None
                columns[fixture_id][feature_name] = _numeric(value, feature_name=feature_name)
    return columns


def _label(
    fixture_id: CanonicalId, results: RecordRepository[MatchResult] | None, *, as_of: UtcDatetime
) -> MatchWinnerSelection | None:
    if results is None:
        return None
    result_id = derive_canonical_id(EntityType.MATCH_RESULT, fixture_id)
    result = results.get(result_id, known_at=as_of)
    if result is None or not result.status.has_countable_result:
        return None
    margin = result.full_time.goal_margin
    if margin > 0:
        return MatchWinnerSelection.HOME
    if margin < 0:
        return MatchWinnerSelection.AWAY
    return MatchWinnerSelection.DRAW


def build_training_frame(
    fixture_ids: Sequence[CanonicalId],
    *,
    fixtures: RecordRepository[Fixture],
    results: RecordRepository[MatchResult] | None,
    team_feature_sources: Sequence[FeatureSource],
    fixture_feature_sources: Sequence[FeatureSource],
    as_of: UtcDatetime,
) -> TrainingFrame:
    """Assemble one `TrainingRow` per fixture in `fixture_ids`, from every
    source in `team_feature_sources` (queried per team, prefixed
    `home_team_`/`away_team_`) and `fixture_feature_sources` (queried per
    fixture, unprefixed).

    Args:
        fixture_ids: Which fixtures to build rows for. A genuine training
            call passes finished fixtures; a genuine prediction call passes
            fixtures with no result yet -- both go through this one
            function, since neither needs different feature-assembly logic,
            only a different `results` outcome.
        fixtures: Silver `Fixture` repository, for each fixture's own teams
            and to confirm the fixture itself is known as of `as_of`.
        results: Silver `MatchResult` repository, for the label. `None`
            omits every row's label unconditionally -- the shape a genuine
            prediction-serving call has no use for a results repository at
            all, rather than one it must remember to pass but ignore.
        team_feature_sources: `EntityType.TEAM`-registered sources.
        fixture_feature_sources: `EntityType.FIXTURE`-registered sources.
        as_of: The point-in-time cutoff, passed through unchanged to every
            source's own `get_features` and to the label lookup.

    Returns:
        A `TrainingFrame` covering every fixture in `fixture_ids` that was
        itself known as of `as_of`; an unknown fixture is skipped, matching
        every feature module's own "nothing computable, not an error"
        convention rather than raising.

    Raises:
        DomainError: If a source in `team_feature_sources` is not
            `EntityType.TEAM`-registered, if a source in
            `fixture_feature_sources` is not `EntityType.FIXTURE`-registered,
            or if any source produces a non-numeric feature value.
    """
    _validate_sources(team_feature_sources, expected=EntityType.TEAM)
    _validate_sources(fixture_feature_sources, expected=EntityType.FIXTURE)

    known_fixtures: dict[CanonicalId, Fixture] = {}
    for fixture_id in fixture_ids:
        fixture = fixtures.get(fixture_id, known_at=as_of)
        if fixture is not None:
            known_fixtures[fixture_id] = fixture

    team_ids = sorted(
        {fixture.home_team_id for fixture in known_fixtures.values()}
        | {fixture.away_team_id for fixture in known_fixtures.values()}
    )
    team_columns = _team_columns(team_feature_sources, team_ids, as_of=as_of)
    fixture_columns = _fixture_columns(
        fixture_feature_sources, list(known_fixtures.keys()), as_of=as_of
    )

    feature_names = tuple(
        [
            f"{_HOME_TEAM_PREFIX}{name}"
            for source in team_feature_sources
            for name in source.definition.feature_names
        ]
        + [
            f"{_AWAY_TEAM_PREFIX}{name}"
            for source in team_feature_sources
            for name in source.definition.feature_names
        ]
        + [name for source in fixture_feature_sources for name in source.definition.feature_names]
    )

    rows = []
    for fixture_id, fixture in known_fixtures.items():
        home_values = team_columns[fixture.home_team_id]
        away_values = team_columns[fixture.away_team_id]
        features: dict[str, float] = {
            **{f"{_HOME_TEAM_PREFIX}{name}": value for name, value in home_values.items()},
            **{f"{_AWAY_TEAM_PREFIX}{name}": value for name, value in away_values.items()},
            **fixture_columns[fixture_id],
        }
        rows.append(
            TrainingRow(
                fixture_id=fixture_id,
                features=features,
                label=_label(fixture_id, results, as_of=as_of),
            )
        )

    return TrainingFrame(as_of=as_of, feature_names=feature_names, rows=tuple(rows))

"""xG form: rolling expected-goals signals, finishing/defensive efficiency,
and short-term trend, from Understat's per-team match statistics
(`data/providers/understat.py`, M7 commit 1).

Unlike `recent_form`/`home_away`/`rest_and_scheduling`/`elo`, this feature
set needs two secondary Silver record types at once — `MatchTeamStats` for
xG/xGA and `MatchResult` for the actual goals the efficiency features
compare against — which `build.build_feature_frame`'s generic (one
`Fixture` view plus exactly one other) cannot express. Rather than widen
that shared generic for one feature set, this module wires its own
point-in-time views and its own `build_feature_frame`, reusing every other
Feature Store primitive (`PointInTimeView`, `FeatureDefinition`,
`FeatureDefinitionRepository`, `FeatureFrame`/`FeatureRow`,
`validate_frame_columns`) exactly as-is — no protocol changed, nothing new
shared. No `Fixture` view is needed at all: `MatchTeamStats` already
carries `kickoff_utc`, `is_home`, and `fixture_id` denormalized on itself
(per its own docstring, "so a row is interpretable on its own"), so the
join this feature set needs is `MatchTeamStats` + `MatchResult` only, on
`fixture_id`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from soccer_quant.core.identifiers import CanonicalId, EntityType, derive_canonical_id
from soccer_quant.core.types import UtcDatetime
from soccer_quant.data.feature_store.ports import (
    FeatureFrame,
    FeatureRow,
    FeatureValue,
    PointInTimeView,
)
from soccer_quant.data.feature_store.registry import (
    FeatureDefinition,
    FeatureDefinitionRepository,
    validate_frame_columns,
)
from soccer_quant.data.schemas.fixture import MatchResult
from soccer_quant.data.schemas.observations import MatchTeamStats
from soccer_quant.data.storage.ports import RecordRepository

NAME = "xg_form"
VERSION = "v1"

_DEFINED_AT = datetime(2026, 8, 4, 12, 0, tzinfo=UTC)
"""Fixed, not `datetime.now()` — see `recent_form._DEFINED_AT`'s docstring
for why: `FeatureDefinition` equality backs idempotent registration."""

_SHORT_WINDOW = 5
_LONG_WINDOW = 10
"""The same two windows `recent_form` uses, for the same reason
(docs/ROADMAP.md's M7 feature list names 5- and 10-match rolling xG
explicitly); the efficiency and trend features that have no window of
their own in that list share the 10-match (or, for trend, `_SHORT_WINDOW`-
wide paired) window rather than inventing a third."""

DEFINITION = FeatureDefinition(
    name=NAME,
    version=VERSION,
    description=(
        "Rolling xG/xGA over a team's last 5 and 10 matches, finishing and "
        "defensive efficiency against actual goals, and short-term "
        "xG/xGA trend, from Understat match statistics."
    ),
    entity_type=EntityType.TEAM,
    feature_names=(
        "xg_for_last5",
        "xg_for_last10",
        "xga_last5",
        "xga_last10",
        "goals_minus_xg_last10",
        "goals_against_minus_xga_last10",
        "finishing_efficiency_last10",
        "defensive_efficiency_last10",
        "xg_trend",
        "xga_trend",
        "xg_difference_last5",
        "xg_difference_last10",
    ),
    source_entity_types=(EntityType.MATCH_TEAM_STATS, EntityType.MATCH_RESULT),
    transformation_version="1",
    created_at=_DEFINED_AT,
)


@dataclass(frozen=True, slots=True)
class TeamMatchXg:
    """One finished match's actual and expected goals, from one team's own
    perspective."""

    kickoff_utc: datetime
    goals_for: int
    goals_against: int
    expected_goals_for: float
    expected_goals_against: float


def team_xg_history(
    stats: PointInTimeView[MatchTeamStats],
    results: PointInTimeView[MatchResult],
    team_id: CanonicalId,
) -> list[TeamMatchXg]:
    """Every match `team_id` has both an Understat xG row and a countable
    result for, as known at the views' shared `as_of`, oldest first.

    A `MatchTeamStats` row with a `None` `expected_goals`/
    `expected_goals_against` (Understat data Silver validation let through
    but with a value this provider did not supply for that match) or with
    no matching countable `MatchResult` is skipped — nothing computable
    for that match, not an error, mirroring `match_history
    .team_match_history`'s own precedent for an incomplete row.
    """
    matches: list[TeamMatchXg] = []
    for row in stats.iter_records():
        if row.team_id != team_id:
            continue
        if row.expected_goals is None or row.expected_goals_against is None:
            continue

        result_id = derive_canonical_id(EntityType.MATCH_RESULT, row.fixture_id)
        result = results.get(result_id)
        if result is None or not result.status.has_countable_result:
            continue

        goals_for = result.full_time.home if row.is_home else result.full_time.away
        goals_against = result.full_time.away if row.is_home else result.full_time.home
        matches.append(
            TeamMatchXg(
                kickoff_utc=row.kickoff_utc,
                goals_for=goals_for,
                goals_against=goals_against,
                expected_goals_for=row.expected_goals,
                expected_goals_against=row.expected_goals_against,
            )
        )

    matches.sort(key=lambda match: match.kickoff_utc)
    return matches


def _mean(matches: Sequence[TeamMatchXg], value: Callable[[TeamMatchXg], float]) -> float:
    """The mean of `value` across `matches`.

    Only called where the caller has already established `matches` is
    non-empty (`compute`'s `last5`/`last10`, sliced from a `history` already
    checked non-empty) — see `_average` for the general, possibly-empty
    case `_trend` needs.
    """
    return sum(value(match) for match in matches) / len(matches)


def _average(matches: Sequence[TeamMatchXg], value: Callable[[TeamMatchXg], float]) -> float | None:
    """The mean of `value` across `matches`, or `None` if `matches` is empty."""
    if not matches:
        return None
    return _mean(matches, value)


def _ratio(numerator: float | None, denominator: float | None) -> float | None:
    """`numerator / denominator`, or `None` if either side is unavailable or
    the denominator is exactly zero — a team that generated no xG at all
    over the window has no meaningful finishing ratio to report."""
    if numerator is None or denominator is None or denominator == 0:
        return None
    return numerator / denominator


def _trend(history: Sequence[TeamMatchXg], value: Callable[[TeamMatchXg], float]) -> float | None:
    """The most recent `_SHORT_WINDOW`-match average of `value` minus the
    `_SHORT_WINDOW`-match average immediately before it, or `None` if there
    are not yet `2 * _SHORT_WINDOW` matches of history to compare.

    Deliberately a window-over-window comparison, not a single-match delta
    the way `elo.py`'s own `_trend` compares two rating points directly.
    That is the right comparison for Elo, where each point is already a
    smoothed rating; a single match's xG is comparatively noisy on its own,
    so this averages two windows instead of subtracting two raw values.
    """
    if len(history) < _SHORT_WINDOW * 2:
        return None
    recent = history[-_SHORT_WINDOW:]
    preceding = history[-_SHORT_WINDOW * 2 : -_SHORT_WINDOW]
    recent_avg = _average(recent, value)
    preceding_avg = _average(preceding, value)
    if recent_avg is None or preceding_avg is None:  # pragma: no cover
        # Unreachable given the slicing above: both `recent` and `preceding`
        # have exactly `_SHORT_WINDOW` elements whenever this line runs, and
        # `_average` only returns `None` for an empty sequence. Kept as a
        # guard against a future change to the slicing above silently
        # producing an empty window, not exercised by a test for the same
        # reason `dixon_coles.model.fit`'s non-convergence guard is not:
        # forcing it would require breaking the very invariant it protects.
        return None
    return recent_avg - preceding_avg


def compute(
    stats: PointInTimeView[MatchTeamStats],
    results: PointInTimeView[MatchResult],
    team_id: CanonicalId,
) -> dict[str, FeatureValue] | None:
    """xG form features for `team_id`.

    Returns `None` if the team has no match with both an xG row and a
    countable result as of the views' `as_of` — nothing computable, not an
    error (`ports.py`'s own `get_features` contract).
    """
    history = team_xg_history(stats, results, team_id)
    if not history:
        return None

    # Slices of a non-empty `history`, so always non-empty themselves --
    # `_mean` (not the possibly-empty `_average`) is the right tool here.
    last5 = history[-_SHORT_WINDOW:]
    last10 = history[-_LONG_WINDOW:]

    xg_for_5 = _mean(last5, lambda match: match.expected_goals_for)
    xg_for_10 = _mean(last10, lambda match: match.expected_goals_for)
    xga_5 = _mean(last5, lambda match: match.expected_goals_against)
    xga_10 = _mean(last10, lambda match: match.expected_goals_against)

    goals_for_10 = _mean(last10, lambda match: float(match.goals_for))
    goals_against_10 = _mean(last10, lambda match: float(match.goals_against))

    goals_minus_xg_10 = goals_for_10 - xg_for_10
    goals_against_minus_xga_10 = goals_against_10 - xga_10
    xg_difference_5 = xg_for_5 - xga_5
    xg_difference_10 = xg_for_10 - xga_10

    return {
        "xg_for_last5": xg_for_5,
        "xg_for_last10": xg_for_10,
        "xga_last5": xga_5,
        "xga_last10": xga_10,
        "goals_minus_xg_last10": goals_minus_xg_10,
        "goals_against_minus_xga_last10": goals_against_minus_xga_10,
        "finishing_efficiency_last10": _ratio(goals_for_10, xg_for_10),
        "defensive_efficiency_last10": _ratio(goals_against_10, xga_10),
        "xg_trend": _trend(history, lambda match: match.expected_goals_for),
        "xga_trend": _trend(history, lambda match: match.expected_goals_against),
        "xg_difference_last5": xg_difference_5,
        "xg_difference_last10": xg_difference_10,
    }


def build_feature_frame(
    *,
    stats: RecordRepository[MatchTeamStats],
    results: RecordRepository[MatchResult],
    definitions: FeatureDefinitionRepository,
    entity_ids: Sequence[CanonicalId],
    as_of: UtcDatetime,
) -> FeatureFrame:
    """Register `DEFINITION`, compute `compute` for each entity, and return
    the assembled `FeatureFrame` — this feature set's own build wiring (see
    the module docstring for why it does not use `build.build_feature_frame`).

    `definitions.register` is idempotent
    (`FeatureDefinitionRepository.register`'s own contract), so calling this
    repeatedly with the unchanged `DEFINITION` registers it once and is a
    no-op thereafter, exactly as `build.build_feature_frame` behaves.
    """
    definitions.register(DEFINITION)

    stats_view = PointInTimeView(stats, as_of)
    result_view = PointInTimeView(results, as_of)

    rows = []
    for entity_id in entity_ids:
        values = compute(stats_view, result_view, entity_id)
        if values is None:
            continue
        validate_frame_columns(DEFINITION, values.keys())
        rows.append(FeatureRow(entity_id=entity_id, values=values))

    return FeatureFrame(
        feature_set=DEFINITION.name,
        feature_set_version=DEFINITION.version,
        as_of=as_of,
        rows=tuple(rows),
    )

# The xG Feature Pipeline

Developer documentation for the M7 xG data path: `UnderstatProvider` →
Bronze → Silver (`MatchTeamStats`) → the `xg_form` Feature Store definition
→ Gold. Companion to `ARCHITECTURE.md` (system-wide design) and
`ROADMAP.md` (milestone history); this document is scoped to one feature
pipeline, at the level of detail a developer extending it needs.

## 1. Data flow

```mermaid
flowchart LR
    subgraph Vendor
        U[understat.com<br/>getTeamData/team/season]
    end

    subgraph Ingestion["data/ingestion/pipeline.py: ingest()"]
        FR[UnderstatProvider.fetch_raw]
        PA[UnderstatProvider.parse]
        VA[validate_records]
    end

    subgraph Storage["Medallion storage"]
        BR[(Bronze<br/>raw JSON, immutable)]
        SI[(Silver<br/>MatchTeamStats)]
        QU[(Quarantine<br/>rejected candidates)]
    end

    subgraph FeatureStore["data/feature_store/features/xg_form.py"]
        TXH[team_xg_history<br/>joins MatchTeamStats + MatchResult]
        CO[compute<br/>rolling / efficiency / trend]
        AFF[assemble_feature_frame<br/>build.py, shared]
    end

    GO[(Gold<br/>DuckDbParquetFeatureStore)]
    MO[Models<br/>M6 Poisson / Dixon-Coles / evaluation]

    U -->|HTTP GET, X-Requested-With header| FR
    FR --> BR
    FR --> PA --> VA
    VA -->|accepted| SI
    VA -->|rejected + reason| QU
    SI --> TXH
    RS[(Silver<br/>MatchResult<br/>from football_data_co_uk)] --> TXH
    TXH --> CO --> AFF --> GO
    GO -->|get_features point-in-time| MO
```

Two Silver inputs feed `xg_form`, not one: `MatchTeamStats` (this
pipeline's own output) for xG/xGA, and `MatchResult` (football-data.co.uk's
output, M3) for the actual goals the efficiency features compare against.
They join on `fixture_id`, which both adapters derive with the identical
natural-key formula (`derive_canonical_id(FIXTURE, competition_id,
season_id, home_team_id, away_team_id, kickoff_date)`) — see
`data/providers/understat.py`'s module docstring for why that agreement
is load-bearing (no crosswalk step exists between the two providers).

## 2. Why `xg_form` doesn't use `build.build_feature_frame`

Every M4.5/M5 feature set (`recent_form`, `home_away`,
`rest_and_scheduling`, `elo`) reads exactly one `Fixture` view plus one
other Silver repository. `build.build_feature_frame`'s generic is shaped
for that: `(PointInTimeView[Fixture], PointInTimeView[SecondaryT],
entity_id) -> values`.

`xg_form` needs two secondary types (`MatchTeamStats` + `MatchResult`) and
no `Fixture` view at all — `MatchTeamStats` already denormalizes
`kickoff_utc`, `is_home`, and `fixture_id` onto itself, so there is nothing
left for a `Fixture` read to add. Rather than widen the shared generic for
one feature set, `xg_form.build_feature_frame` builds its own two
point-in-time views and hands a bound per-entity callable to
`build.assemble_feature_frame` — the register/loop/validate/assemble
wiring `build_feature_frame` itself now delegates to as well (extracted as
part of M7's maintenance pass, see git history for
`data/feature_store/features/build.py`). Nothing about *how a `FeatureFrame`
gets assembled* is duplicated; only *which views feed the transform*
differs per feature set.

## 3. Point-in-time correctness

Enforced structurally, the same way as every other feature module:

- `team_xg_history` reads both `MatchTeamStats` and `MatchResult`
  exclusively through `PointInTimeView`, so a row whose `ingested_at` is
  after the query's `as_of` is invisible to the join — on *either* input
  independently. A stats row ingested in time but its result not yet
  known (or vice versa) is excluded, not partially counted.
- A `MatchTeamStats` row is only useful once its match has been played
  *and* both the xG figures and the result have been ingested — so a
  team's rolling xG features can never include a fixture that has not
  yet kicked off, without any fixture-specific "before kickoff" filter
  (unlike `elo.py`, which needs one because `TeamRating` can have
  same-day validity).

Tests: `tests/unit/data/feature_store/features/test_xg_form.py`'s
`TestTeamXgHistory` class exercises both halves independently
(`test_a_stats_row_ingested_after_as_of_is_not_seen`,
`test_a_result_ingested_after_as_of_is_not_seen`), and
`test_feature_sets_integration.py::TestXgFormEndToEnd` proves the same
property against the real DuckDB+Parquet Gold backend.

## 4. Feature catalog (`xg_form` v1)

| Feature | Meaning | Window |
|---|---|---|
| `xg_for_last5` / `xg_for_last10` | Mean expected goals scored | last 5 / 10 matches |
| `xga_last5` / `xga_last10` | Mean expected goals conceded | last 5 / 10 matches |
| `goals_minus_xg_last10` | Actual goals scored minus xG scored | last 10 |
| `goals_against_minus_xga_last10` | Actual goals conceded minus xGA | last 10 |
| `finishing_efficiency_last10` | Goals scored ÷ xG scored (ratio; `None` if xG is exactly 0) | last 10 |
| `defensive_efficiency_last10` | Goals conceded ÷ xGA (ratio; `None` if xGA is exactly 0) | last 10 |
| `xg_trend` | Mean xG over the most recent 5 matches minus the mean over the preceding 5 | requires 10 matches, else `None` |
| `xga_trend` | Same, for xGA | requires 10 matches, else `None` |
| `xg_difference_last5` / `_last10` | `xg_for` minus `xga` | last 5 / 10 |

All twelve are computed together in `xg_form.compute`; a team with no
match carrying both an xG row and a countable result returns no row at
all (`None`), matching every other feature module's "nothing computable"
contract rather than raising.

### Why `xg_trend`/`xga_trend` compare two windows, not two points

`elo.py`'s own `_trend` subtracts two individual rating points
(`history[-1] - history[-1-window]`), which is correct there because each
point is already a smoothed rating. A single match's xG is comparatively
noisy on its own, so `xg_form._trend` instead averages two 5-match windows
and subtracts those — see the function's own docstring for the full
reasoning.

## 5. Extending this pipeline

**Adding a feature to `xg_form` itself:** add the computation to
`compute`, add its name to `DEFINITION.feature_names`, and bump
`DEFINITION.version` (a `FeatureDefinition` is immutable once registered —
see `registry.py`) unless you are only changing `transformation_version`
for a same-semantics bug fix. Add a unit test in `test_xg_form.py` with a
hand-computed expected value, following the existing tests' style.

**Adding a second xG-based feature set** (e.g. a fixture-scoped "xG
matchup" combining both teams, mirroring how `elo.py` is fixture-scoped
where `recent_form`/`home_away` are team-scoped): reuse `team_xg_history`
directly rather than re-deriving the `MatchTeamStats`+`MatchResult` join;
it is already public precisely so a second feature set does not have to.

**Adding a third secondary Silver type to some future feature set:**
`build.assemble_feature_frame` takes a single bound
`Callable[[CanonicalId], Mapping[str, FeatureValue] | None]`, so any
number of point-in-time views can feed it — build them, close over them in
a lambda (as `xg_form.build_feature_frame` does), and pass that lambda in.
No further changes to `build.py` should be necessary.

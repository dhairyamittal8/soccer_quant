-- =============================================================================
-- 10_team_form.sql -- rolling 5- and 10-match team form, point in time.
--
-- Grain: one row per (match, team), i.e. two rows per match.
--
-- Every number on a row uses ONLY that team's earlier matches. The windows
-- end at `1 PRECEDING`, so the match being described never contributes to its
-- own form, and nothing dated after it can either. Ordering is by match_date
-- with match_id as a deterministic tie-break; `analytics.db` refuses to load
-- data where a team plays twice on one date, so "earlier row" and "earlier
-- date" mean the same thing here.
--
-- Rates are means over however many earlier matches exist (fewer than 5 or 10
-- early in a team's history); `matches_last5/10` says how many. A team's first
-- match has NULL form and matches_last5 = 0.
--
-- Elo deltas compare the team's pre-match Elo with its pre-match Elo 5 or 10
-- matches earlier. Both are pre-match ratings from `research.walkforward`,
-- which only ever saw earlier results, so the delta is leakage-free too. It
-- includes the between-season pull toward the league mean.
-- =============================================================================

WITH team_matches AS (
    -- Unpivot each match into the home side's view and the away side's view.
    SELECT
        m.match_id,
        m.league_code,
        m.season,
        m.match_date,
        m.home_team                                       AS team,
        m.away_team                                       AS opponent,
        'home'                                            AS side,
        m.home_goals                                      AS goals_for,
        m.away_goals                                      AS goals_against,
        CASE WHEN m.home_goals > m.away_goals THEN 3
             WHEN m.home_goals = m.away_goals THEN 1
             ELSE 0 END                                   AS points,
        r.elo_home                                        AS elo_pre
    FROM matches AS m
    LEFT JOIN pre_match_ratings AS r USING (match_id)

    UNION ALL

    SELECT
        m.match_id,
        m.league_code,
        m.season,
        m.match_date,
        m.away_team,
        m.home_team,
        'away',
        m.away_goals,
        m.home_goals,
        CASE WHEN m.away_goals > m.home_goals THEN 3
             WHEN m.away_goals = m.home_goals THEN 1
             ELSE 0 END,
        r.elo_away
    FROM matches AS m
    LEFT JOIN pre_match_ratings AS r USING (match_id)
),

rolling AS (
    SELECT
        tm.*,
        -- How many earlier matches each window actually covers.
        COUNT(*)            OVER last5  AS matches_last5,
        COUNT(*)            OVER last10 AS matches_last10,
        -- Points: totals (the feature store's convention) and per game.
        SUM(points)         OVER last5  AS points_last5,
        SUM(points)         OVER last10 AS points_last10,
        AVG(points)         OVER last5  AS ppg_last5,
        AVG(points)         OVER last10 AS ppg_last10,
        -- Goals for and against, per match.
        AVG(goals_for)      OVER last5  AS goals_for_last5,
        AVG(goals_for)      OVER last10 AS goals_for_last10,
        AVG(goals_against)  OVER last5  AS goals_against_last5,
        AVG(goals_against)  OVER last10 AS goals_against_last10,
        -- Wins in the window, as an example of conditional aggregation over a
        -- window frame.
        COUNT(*) FILTER (WHERE points = 3) OVER last10 AS wins_last10,
        -- Rating change across the window, from strictly earlier ratings.
        elo_pre - LAG(elo_pre, 5)  OVER by_team AS elo_delta_last5,
        elo_pre - LAG(elo_pre, 10) OVER by_team AS elo_delta_last10,
        -- Days since the previous match.
        DATE_DIFF('day', LAG(match_date) OVER by_team, match_date) AS rest_days
    FROM team_matches AS tm
    WINDOW
        by_team AS (PARTITION BY team ORDER BY match_date, match_id),
        last5   AS (PARTITION BY team ORDER BY match_date, match_id
                    ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING),
        last10  AS (PARTITION BY team ORDER BY match_date, match_id
                    ROWS BETWEEN 10 PRECEDING AND 1 PRECEDING)
)

SELECT
    match_id,
    league_code,
    season,
    match_date,
    team,
    opponent,
    side,
    matches_last5,
    matches_last10,
    points_last5,
    points_last10,
    ppg_last5,
    ppg_last10,
    goals_for_last5,
    goals_for_last10,
    goals_against_last5,
    goals_against_last10,
    goals_for_last10 - goals_against_last10 AS goal_diff_last10,
    wins_last10,
    elo_pre,
    elo_delta_last5,
    elo_delta_last10,
    rest_days
FROM rolling
ORDER BY match_date, match_id, side DESC;

-- =============================================================================
-- 20_market_spreads_clv.sql -- model vs market: implied-probability spreads,
-- line moves and closing-line value.
--
-- Grain: one row per (match, model, 1X2 selection).
--
-- Definitions (the same as the study's, so the numbers reconcile):
--   p_open_fair / p_close_fair  Pinnacle's Shin de-vigged pre-closing / closing
--                               probability, as stored in odds_snapshots.
--   overround                   sum of 1/price across the three selections of
--                               one Pinnacle book (1.0 = no margin).
--   line_move                   p_close_fair - p_open_fair: how far the sharp
--                               market moved between the bettable price and
--                               kickoff.
--   spread_open / spread_close  p_model - p_open_fair / p_close_fair: the model's
--                               disagreement with the market, in probability
--                               points.
--   best_ev                     p_model * best_price - 1, at the best
--                               pre-closing price across six books (the price a
--                               line-shopping bettor gets; never a closing price).
--   clv                         best_price * p_close_fair - 1, the
--                               `research.betting` definition: positive means
--                               the price beat where the sharpest market closed.
--   moved_toward_model          did the line move in the direction the model
--                               disagreed with the opening price?
--
-- The season split mirrors `research.study`: 2016-19 is validation (every
-- choice was made there), 2019-25 is the held-out test.
-- =============================================================================

WITH book AS (
    -- Pinnacle and best-of-six 1X2 prices, with each Pinnacle book's overround
    -- computed by a window over its three selections.
    SELECT
        o.match_id,
        o.source,
        o.snapshot,
        o.selection,
        o.price,
        o.book,
        o.fair_probability,
        SUM(1.0 / o.price) OVER (PARTITION BY o.match_id, o.source, o.snapshot) AS overround
    FROM odds_snapshots AS o
    WHERE o.market = '1x2'
      AND o.source IN ('pinnacle', 'best_of_six')
),

market AS (
    -- Pivot to one row per (match, selection) with conditional aggregation.
    SELECT
        match_id,
        selection,
        MAX(price)            FILTER (WHERE source = 'pinnacle'    AND snapshot = 'open')  AS pinnacle_open_price,
        MAX(price)            FILTER (WHERE source = 'pinnacle'    AND snapshot = 'close') AS pinnacle_close_price,
        MAX(fair_probability) FILTER (WHERE source = 'pinnacle'    AND snapshot = 'open')  AS p_open_fair,
        MAX(fair_probability) FILTER (WHERE source = 'pinnacle'    AND snapshot = 'close') AS p_close_fair,
        MAX(overround)        FILTER (WHERE source = 'pinnacle'    AND snapshot = 'open')  AS pinnacle_open_overround,
        MAX(overround)        FILTER (WHERE source = 'pinnacle'    AND snapshot = 'close') AS pinnacle_close_overround,
        MAX(price)            FILTER (WHERE source = 'best_of_six' AND snapshot = 'open')  AS best_price,
        MAX(book)             FILTER (WHERE source = 'best_of_six' AND snapshot = 'open')  AS best_book
    FROM book
    GROUP BY match_id, selection
),

predictions AS (
    -- Unpivot each model's (home, draw, away) triple to one row per selection.
    SELECT match_id, model, 'H' AS selection, p_home AS p_model FROM model_predictions
    UNION ALL
    SELECT match_id, model, 'D', p_draw FROM model_predictions
    UNION ALL
    SELECT match_id, model, 'A', p_away FROM model_predictions
)

SELECT
    p.match_id,
    m.league_code,
    m.season,
    CASE
        WHEN m.season < 2016 THEN 'development'
        WHEN m.season <= 2018 THEN 'validation_2016_19'
        WHEN m.season <= 2024 THEN 'test_2019_25'
        ELSE 'live'
    END                                                   AS season_split,
    m.match_date,
    p.model,
    p.selection,
    p.p_model,
    mk.pinnacle_open_price,
    mk.pinnacle_close_price,
    mk.pinnacle_open_overround,
    mk.pinnacle_close_overround,
    mk.p_open_fair,
    mk.p_close_fair,
    mk.p_close_fair - mk.p_open_fair                      AS line_move,
    p.p_model - mk.p_open_fair                            AS spread_open,
    p.p_model - mk.p_close_fair                           AS spread_close,
    mk.best_price,
    mk.best_book,
    1.0 / mk.best_price                                   AS best_implied_probability,
    p.p_model * mk.best_price - 1.0                       AS best_ev,
    mk.best_price * mk.p_close_fair - 1.0                 AS clv,
    SIGN(p.p_model - mk.p_open_fair) = SIGN(mk.p_close_fair - mk.p_open_fair)
        AND mk.p_close_fair <> mk.p_open_fair             AS moved_toward_model
FROM predictions AS p
JOIN matches AS m USING (match_id)
LEFT JOIN market AS mk USING (match_id, selection)
ORDER BY m.match_date, p.match_id, p.model,
         CASE p.selection WHEN 'H' THEN 1 WHEN 'D' THEN 2 ELSE 3 END;

-- =============================================================================
-- 30_strategy_performance.sql -- backtest scorecard by league, season and
-- bet-size bucket.
--
-- Grain: one row per (strategy, dimension, bucket), where dimension is one of
-- 'overall', 'league', 'season' or 'stake_bucket'. Every bet appears once in
-- each dimension, so each dimension's buckets add back up to 'overall'.
--
-- Metrics:
--   win_rate            share of bets that won
--   flat_roi            mean profit per 1-unit stake (`betting.summarize`'s roi)
--   mean_clv            mean closing-line value, recomputed here from the
--                       Pinnacle closing snapshot rather than read back from
--                       backtest_bets.clv, so this file cross-checks the study
--   beat_close_rate     share of bets with clv > 0
--   kelly_staked/pnl    totals under the 25% Kelly policy (stake capped at 2%
--                       of that morning's bankroll)
--   kelly_roi           kelly_pnl / kelly_staked
--   max_drawdown_units  largest peak-to-trough fall of cumulative flat-stake
--                       profit within the bucket, in units, bets taken in date
--                       order (the peak includes the starting point, 0)
--   kelly_max_drawdown  largest fractional fall of the Kelly bankroll, day by
--                       day (`risk.metrics.maximum_drawdown`'s definition);
--                       only meaningful for the whole strategy, so it is set on
--                       the 'overall' row and NULL elsewhere
--
-- Stake buckets use kelly_stake / bankroll_before, the fraction of that
-- morning's bankroll the bet received.
-- =============================================================================

WITH bets AS (
    SELECT
        b.*,
        m.league_code,
        m.season,
        b.kelly_stake / b.bankroll_before                   AS stake_fraction,
        CASE
            WHEN b.kelly_stake / b.bankroll_before < 0.005 THEN '0-0.5%'
            WHEN b.kelly_stake / b.bankroll_before < 0.010 THEN '0.5-1%'
            ELSE '1-2%'
        END                                                 AS stake_bucket,
        -- CLV from first principles: price taken x Pinnacle's fair closing
        -- probability for the same selection, minus one.
        b.price * c.fair_probability - 1.0                  AS clv_recomputed
    FROM backtest_bets AS b
    JOIN matches AS m USING (match_id)
    LEFT JOIN odds_snapshots AS c
           ON c.match_id = b.match_id
          AND c.source = 'pinnacle'
          AND c.snapshot = 'close'
          AND c.market = '1x2'
          AND c.selection = b.selection
),

expanded AS (
    -- One copy of each bet per dimension it is reported under.
    SELECT *, 'overall'      AS dimension, 'all'                    AS bucket FROM bets
    UNION ALL
    SELECT *, 'league',       league_code                                    FROM bets
    UNION ALL
    SELECT *, 'season',       CAST(season AS VARCHAR)                        FROM bets
    UNION ALL
    SELECT *, 'stake_bucket', stake_bucket                                   FROM bets
),

running AS (
    -- Cumulative flat-stake profit within each bucket, in bet order.
    SELECT
        *,
        SUM(flat_profit) OVER bucket_path AS cumulative_profit
    FROM expanded
    WINDOW bucket_path AS (
        PARTITION BY strategy, dimension, bucket
        ORDER BY bet_date, bet_id
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    )
),

drawdown AS (
    SELECT
        *,
        GREATEST(
            0.0,
            MAX(cumulative_profit) OVER (
                PARTITION BY strategy, dimension, bucket
                ORDER BY bet_date, bet_id
                ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
            )
        ) - cumulative_profit AS drawdown_units
    FROM running
),

daily_bankroll AS (
    -- The Kelly bankroll at the end of each betting day. Every bet on a day
    -- was sized off the same morning bankroll, so end = morning + day's P&L.
    SELECT
        strategy,
        bet_date,
        MAX(bankroll_before) + SUM(kelly_pnl) AS bankroll_end
    FROM backtest_bets
    GROUP BY strategy, bet_date
),

kelly_drawdown AS (
    SELECT
        d.strategy,
        MAX(1.0 - d.bankroll_end / GREATEST(s.start_bankroll, d.peak_so_far)) AS kelly_max_drawdown
    FROM (
        SELECT
            strategy,
            bet_date,
            bankroll_end,
            MAX(bankroll_end) OVER (
                PARTITION BY strategy ORDER BY bet_date
                ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
            ) AS peak_so_far
        FROM daily_bankroll
    ) AS d
    JOIN (
        -- The starting bankroll: the first betting day's morning bankroll.
        SELECT strategy, ARG_MIN(bankroll_before, bet_date) AS start_bankroll
        FROM backtest_bets
        GROUP BY strategy
    ) AS s USING (strategy)
    GROUP BY d.strategy
)

SELECT
    dd.strategy,
    dd.dimension,
    dd.bucket,
    COUNT(*)                                          AS n_bets,
    COUNT(*) FILTER (WHERE dd.won)                    AS n_won,
    AVG(CASE WHEN dd.won THEN 1.0 ELSE 0.0 END)       AS win_rate,
    AVG(dd.flat_profit)                               AS flat_roi,
    SUM(dd.flat_profit)                               AS flat_profit,
    AVG(dd.clv_recomputed)                            AS mean_clv,
    AVG(CASE WHEN dd.clv_recomputed > 0 THEN 1.0 ELSE 0.0 END)
        FILTER (WHERE dd.clv_recomputed IS NOT NULL)  AS beat_close_rate,
    AVG(dd.price)                                     AS mean_odds,
    AVG(dd.stake_fraction)                            AS mean_stake_fraction,
    SUM(dd.kelly_stake)                               AS kelly_staked,
    SUM(dd.kelly_pnl)                                 AS kelly_pnl,
    SUM(dd.kelly_pnl) / NULLIF(SUM(dd.kelly_stake), 0) AS kelly_roi,
    MAX(dd.drawdown_units)                            AS max_drawdown_units,
    CASE WHEN dd.dimension = 'overall'
         THEN ANY_VALUE(k.kelly_max_drawdown) END     AS kelly_max_drawdown
FROM drawdown AS dd
LEFT JOIN kelly_drawdown AS k USING (strategy)
GROUP BY dd.strategy, dd.dimension, dd.bucket
ORDER BY
    dd.strategy,
    CASE dd.dimension
        WHEN 'overall' THEN 1 WHEN 'league' THEN 2 WHEN 'season' THEN 3 ELSE 4
    END,
    dd.bucket;

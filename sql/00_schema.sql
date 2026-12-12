-- =============================================================================
-- 00_schema.sql -- the relational model behind the SQL analytics layer.
--
-- The walk-forward study (`soccer_quant.research`) keeps everything in one wide
-- pandas DataFrame: one row per match, with ~150 columns for odds, de-vigged
-- probabilities, ratings and model outputs. That shape is right for vectorised
-- model fitting and wrong for ad-hoc analysis, so `soccer_quant.analytics.db`
-- splits it into the six normalised tables below and loads them into DuckDB.
--
-- Nothing here feeds back into the study: the tables are a read-only
-- projection of `StudyResult.table` and of `research.betting.select_bets`
-- output, rebuilt from scratch on every load.
--
-- Conventions
--   * `match_id` is `core.identifiers.derive_canonical_id(FIXTURE, league,
--     season, date, home, away)`: deterministic, so the same match always gets
--     the same key across loads.
--   * Probabilities are in [0, 1]; prices are decimal odds (> 1).
--   * `season` is the starting year (2019 = 2019-20), as in the study.
-- =============================================================================

-- One row per competition the study covers (`research.football_data.LEAGUES`).
CREATE TABLE leagues (
    league_code VARCHAR PRIMARY KEY,          -- football-data.co.uk code: E0, SP1, ...
    name        VARCHAR NOT NULL,
    country     VARCHAR NOT NULL,             -- ISO-3166 alpha-3: ENG, ESP, ...
    tier        INTEGER NOT NULL CHECK (tier IN (1, 2))
);

-- One row per played match: the facts, with no prices or model output.
CREATE TABLE matches (
    match_id             VARCHAR PRIMARY KEY,
    league_code          VARCHAR NOT NULL REFERENCES leagues (league_code),
    season               INTEGER NOT NULL,
    match_date           DATE    NOT NULL,
    home_team            VARCHAR NOT NULL,
    away_team            VARCHAR NOT NULL,
    home_goals           INTEGER NOT NULL CHECK (home_goals >= 0),
    away_goals           INTEGER NOT NULL CHECK (away_goals >= 0),
    home_shots           DOUBLE,                 -- NULL where the source has no shot data
    away_shots           DOUBLE,
    home_shots_on_target DOUBLE,
    away_shots_on_target DOUBLE,
    result               VARCHAR NOT NULL CHECK (result IN ('H', 'D', 'A')),
    over_2_5             BOOLEAN NOT NULL,
    CHECK (home_team <> away_team)
);

-- Every quoted price, in long format: one row per match, price source,
-- snapshot, market and selection.
--
--   source   'pinnacle'          Pinnacle (PS*/PSC*), the sharp benchmark
--            'betfair_exchange'  Betfair Exchange back prices (BFE*/BFEC*)
--            'best_of_six'       best pre-closing price across the study's six
--                                named books; `book` says which one offered it
--            'best_live'         the same over the wider live-board book set
--            'market_average'    football-data.co.uk's closing average (AvgC*)
--   snapshot 'open'  = football-data.co.uk's pre-closing price, sampled the
--                      Friday (midweek: Tuesday) before kickoff; the price a
--                      bettor could act on.
--            'close' = the closing price, used only to score bets.
--   fair_probability is the Shin de-vigged probability the study itself
--   computed (`football_data.add_fair_probabilities`), NULL where the study
--   does not de-vig that source.
CREATE TABLE odds_snapshots (
    match_id         VARCHAR NOT NULL REFERENCES matches (match_id),
    source           VARCHAR NOT NULL CHECK (
        source IN ('pinnacle', 'betfair_exchange', 'best_of_six', 'best_live', 'market_average')
    ),
    snapshot         VARCHAR NOT NULL CHECK (snapshot IN ('open', 'close')),
    market           VARCHAR NOT NULL CHECK (market IN ('1x2', 'ou_2_5')),
    selection        VARCHAR NOT NULL CHECK (selection IN ('H', 'D', 'A', 'over', 'under')),
    price            DOUBLE  NOT NULL CHECK (price > 1.0),
    book             VARCHAR,
    fair_probability DOUBLE CHECK (fair_probability BETWEEN 0.0 AND 1.0),
    PRIMARY KEY (match_id, source, snapshot, market, selection)
);

-- Ratings each side carried into the match, computed only from earlier
-- matches by `research.walkforward` (Elo) and the weekly Dixon-Coles refit.
CREATE TABLE pre_match_ratings (
    match_id  VARCHAR PRIMARY KEY REFERENCES matches (match_id),
    elo_home  DOUBLE,
    elo_away  DOUBLE,
    elo_diff  DOUBLE,                         -- home minus away, before home advantage
    dc_lambda DOUBLE,                         -- Dixon-Coles expected home goals
    dc_mu     DOUBLE                          -- Dixon-Coles expected away goals
);

-- Out-of-sample 1X2 probabilities, one row per match and model. A model with
-- no prediction for a match (burn-in seasons) simply has no row.
CREATE TABLE model_predictions (
    match_id VARCHAR NOT NULL REFERENCES matches (match_id),
    model    VARCHAR NOT NULL CHECK (
        model IN ('elo', 'dixon_coles', 'lightgbm', 'linear_stacking', 'log_pool',
                  'closing_challenge')
    ),
    p_home   DOUBLE NOT NULL CHECK (p_home BETWEEN 0.0 AND 1.0),
    p_draw   DOUBLE NOT NULL CHECK (p_draw BETWEEN 0.0 AND 1.0),
    p_away   DOUBLE NOT NULL CHECK (p_away BETWEEN 0.0 AND 1.0),
    p_over   DOUBLE CHECK (p_over BETWEEN 0.0 AND 1.0),   -- Dixon-Coles only
    PRIMARY KEY (match_id, model)
);

-- Every bet a backtested strategy placed (`research.betting.select_bets`),
-- with the stake the platform's 25% Kelly policy would have put on it.
--
-- kelly_stake / bankroll_before / kelly_pnl come from
-- `analytics.db.kelly_stakes`, which replays `betting.kelly_path` bet by bet:
-- every bet on a given day is sized off that morning's bankroll, capped at 2%.
CREATE TABLE backtest_bets (
    bet_id          INTEGER PRIMARY KEY,
    strategy        VARCHAR NOT NULL,
    match_id        VARCHAR NOT NULL REFERENCES matches (match_id),
    bet_date        DATE    NOT NULL,
    selection       VARCHAR NOT NULL CHECK (selection IN ('H', 'D', 'A')),
    book            VARCHAR,
    price           DOUBLE  NOT NULL CHECK (price > 1.0),
    p_model         DOUBLE  NOT NULL,
    p_close         DOUBLE,                   -- Pinnacle's Shin-de-vigged closing probability
    ev              DOUBLE  NOT NULL,         -- p_model * price - 1
    won             BOOLEAN NOT NULL,
    flat_profit     DOUBLE  NOT NULL,         -- profit on a 1-unit stake
    clv             DOUBLE,                   -- price * p_close - 1
    kelly_stake     DOUBLE  NOT NULL CHECK (kelly_stake >= 0.0),
    bankroll_before DOUBLE  NOT NULL CHECK (bankroll_before > 0.0),
    kelly_pnl       DOUBLE  NOT NULL
);

CREATE INDEX matches_league_season ON matches (league_code, season);
CREATE INDEX backtest_bets_strategy ON backtest_bets (strategy, bet_date);

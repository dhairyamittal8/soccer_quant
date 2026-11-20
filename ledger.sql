BEGIN TRANSACTION;
CREATE TABLE api_fetches (
    fetch_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    fetched_at        TEXT    NOT NULL,
    endpoint          TEXT    NOT NULL,
    sport_key         TEXT    NOT NULL,
    status_code       INTEGER NOT NULL,
    credits_used      INTEGER,
    credits_remaining INTEGER,
    credits_last      INTEGER,
    event_count       INTEGER NOT NULL DEFAULT 0
);
INSERT INTO "api_fetches" VALUES(1,'2026-11-09T12:36:10.882431+00:00','events','soccer_epl',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(2,'2026-11-09T12:36:11.074146+00:00','events','soccer_spain_la_liga',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(3,'2026-11-09T12:36:11.318613+00:00','events','soccer_germany_bundesliga',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(4,'2026-11-09T12:36:11.549673+00:00','events','soccer_italy_serie_a',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(5,'2026-11-09T12:36:11.738406+00:00','events','soccer_france_ligue_one',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(6,'2026-11-09T12:36:11.967053+00:00','events','soccer_uefa_champs_league',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(7,'2026-11-18T00:18:08.585708+00:00','events','soccer_epl',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(8,'2026-11-18T00:18:08.660132+00:00','events','soccer_spain_la_liga',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(9,'2026-11-18T00:18:08.787706+00:00','events','soccer_germany_bundesliga',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(10,'2026-11-18T00:18:08.914225+00:00','events','soccer_italy_serie_a',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(11,'2026-11-18T00:18:09.039143+00:00','events','soccer_france_ligue_one',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(12,'2026-11-18T00:18:09.161453+00:00','events','soccer_uefa_champs_league',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(13,'2026-11-18T06:18:32.612858+00:00','events','soccer_epl',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(14,'2026-11-18T06:18:32.696889+00:00','events','soccer_spain_la_liga',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(15,'2026-11-18T06:18:32.821776+00:00','events','soccer_germany_bundesliga',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(16,'2026-11-18T06:18:32.943327+00:00','events','soccer_italy_serie_a',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(17,'2026-11-18T06:18:33.020845+00:00','events','soccer_france_ligue_one',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(18,'2026-11-18T06:18:33.139807+00:00','events','soccer_uefa_champs_league',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(19,'2026-11-18T13:17:53.209052+00:00','events','soccer_epl',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(20,'2026-11-18T13:17:53.290054+00:00','events','soccer_spain_la_liga',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(21,'2026-11-18T13:17:53.407267+00:00','events','soccer_germany_bundesliga',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(22,'2026-11-18T13:17:53.531017+00:00','events','soccer_italy_serie_a',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(23,'2026-11-18T13:17:53.654235+00:00','events','soccer_france_ligue_one',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(24,'2026-11-18T13:17:53.786634+00:00','events','soccer_uefa_champs_league',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(25,'2026-11-18T19:18:08.568606+00:00','events','soccer_epl',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(26,'2026-11-18T19:18:08.657818+00:00','events','soccer_spain_la_liga',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(27,'2026-11-18T19:18:08.746803+00:00','events','soccer_germany_bundesliga',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(28,'2026-11-18T19:18:08.876500+00:00','events','soccer_italy_serie_a',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(29,'2026-11-18T19:18:08.967007+00:00','events','soccer_france_ligue_one',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(30,'2026-11-18T19:18:09.083923+00:00','events','soccer_uefa_champs_league',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(31,'2026-11-19T01:18:28.539691+00:00','events','soccer_epl',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(32,'2026-11-19T01:18:28.622560+00:00','events','soccer_spain_la_liga',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(33,'2026-11-19T01:18:28.699325+00:00','events','soccer_germany_bundesliga',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(34,'2026-11-19T01:18:28.774367+00:00','events','soccer_italy_serie_a',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(35,'2026-11-19T01:18:28.850650+00:00','events','soccer_france_ligue_one',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(36,'2026-11-19T01:18:28.964798+00:00','events','soccer_uefa_champs_league',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(37,'2026-11-19T08:18:01.849312+00:00','events','soccer_epl',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(38,'2026-11-19T08:18:01.935369+00:00','events','soccer_spain_la_liga',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(39,'2026-11-19T08:18:02.060403+00:00','events','soccer_germany_bundesliga',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(40,'2026-11-19T08:18:02.143181+00:00','events','soccer_italy_serie_a',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(41,'2026-11-19T08:18:02.269926+00:00','events','soccer_france_ligue_one',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(42,'2026-11-19T08:18:02.348416+00:00','events','soccer_uefa_champs_league',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(43,'2026-11-19T14:18:03.915429+00:00','events','soccer_epl',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(44,'2026-11-19T14:18:04.005808+00:00','events','soccer_spain_la_liga',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(45,'2026-11-19T14:18:04.089253+00:00','events','soccer_germany_bundesliga',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(46,'2026-11-19T14:18:04.208521+00:00','events','soccer_italy_serie_a',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(47,'2026-11-19T14:18:04.326896+00:00','events','soccer_france_ligue_one',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(48,'2026-11-19T14:18:04.401602+00:00','events','soccer_uefa_champs_league',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(49,'2026-11-19T20:18:07.237347+00:00','events','soccer_epl',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(50,'2026-11-19T20:18:07.316878+00:00','events','soccer_spain_la_liga',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(51,'2026-11-19T20:18:07.398430+00:00','events','soccer_germany_bundesliga',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(52,'2026-11-19T20:18:07.493471+00:00','events','soccer_italy_serie_a',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(53,'2026-11-19T20:18:07.590011+00:00','events','soccer_france_ligue_one',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(54,'2026-11-19T20:18:07.706052+00:00','events','soccer_uefa_champs_league',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(55,'2026-11-20T02:18:30.681229+00:00','events','soccer_epl',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(56,'2026-11-20T02:18:30.757167+00:00','events','soccer_spain_la_liga',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(57,'2026-11-20T02:18:30.866566+00:00','events','soccer_germany_bundesliga',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(58,'2026-11-20T02:18:30.978953+00:00','events','soccer_italy_serie_a',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(59,'2026-11-20T02:18:31.053752+00:00','events','soccer_france_ligue_one',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(60,'2026-11-20T02:18:31.131891+00:00','events','soccer_uefa_champs_league',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(61,'2026-11-20T09:17:59.126663+00:00','events','soccer_epl',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(62,'2026-11-20T09:17:59.202784+00:00','events','soccer_spain_la_liga',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(63,'2026-11-20T09:17:59.282636+00:00','events','soccer_germany_bundesliga',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(64,'2026-11-20T09:17:59.396867+00:00','events','soccer_italy_serie_a',200,0,500,0,20);
INSERT INTO "api_fetches" VALUES(65,'2026-11-20T09:17:59.512688+00:00','events','soccer_france_ligue_one',200,0,500,0,18);
INSERT INTO "api_fetches" VALUES(66,'2026-11-20T09:17:59.632941+00:00','events','soccer_uefa_champs_league',200,0,500,0,18);
CREATE TABLE backtest_trials (
    trial_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at           TEXT NOT NULL,
    strategy         TEXT NOT NULL,
    code_fingerprint TEXT NOT NULL,
    data_fingerprint TEXT NOT NULL
);
INSERT INTO "backtest_trials" VALUES(1,'2026-11-07T02:06:09.784064+00:00','elo','34d1239837076925588c448f5db98e56','86c4ec3dd7dddf537989c6702ed7d1ddb3deef946fb0d3fb7c0d2efbbcd020e1');
INSERT INTO "backtest_trials" VALUES(2,'2026-11-07T02:06:09.784064+00:00','poisson','34d1239837076925588c448f5db98e56','86c4ec3dd7dddf537989c6702ed7d1ddb3deef946fb0d3fb7c0d2efbbcd020e1');
INSERT INTO "backtest_trials" VALUES(3,'2026-11-07T02:06:09.784064+00:00','dixon_coles','34d1239837076925588c448f5db98e56','86c4ec3dd7dddf537989c6702ed7d1ddb3deef946fb0d3fb7c0d2efbbcd020e1');
INSERT INTO "backtest_trials" VALUES(4,'2026-11-07T02:06:09.784064+00:00','lightgbm','34d1239837076925588c448f5db98e56','86c4ec3dd7dddf537989c6702ed7d1ddb3deef946fb0d3fb7c0d2efbbcd020e1');
INSERT INTO "backtest_trials" VALUES(5,'2026-11-07T02:06:09.784064+00:00','blend_elo','34d1239837076925588c448f5db98e56','86c4ec3dd7dddf537989c6702ed7d1ddb3deef946fb0d3fb7c0d2efbbcd020e1');
INSERT INTO "backtest_trials" VALUES(6,'2026-11-07T02:06:09.784064+00:00','blend_dixon_coles','34d1239837076925588c448f5db98e56','86c4ec3dd7dddf537989c6702ed7d1ddb3deef946fb0d3fb7c0d2efbbcd020e1');
INSERT INTO "backtest_trials" VALUES(7,'2026-11-07T02:06:09.784064+00:00','consensus_ev','34d1239837076925588c448f5db98e56','86c4ec3dd7dddf537989c6702ed7d1ddb3deef946fb0d3fb7c0d2efbbcd020e1');
INSERT INTO "backtest_trials" VALUES(8,'2026-11-07T02:06:09.784064+00:00','totals_poisson','34d1239837076925588c448f5db98e56','86c4ec3dd7dddf537989c6702ed7d1ddb3deef946fb0d3fb7c0d2efbbcd020e1');
INSERT INTO "backtest_trials" VALUES(9,'2026-11-07T02:06:09.784064+00:00','totals_dixon_coles','34d1239837076925588c448f5db98e56','86c4ec3dd7dddf537989c6702ed7d1ddb3deef946fb0d3fb7c0d2efbbcd020e1');
INSERT INTO "backtest_trials" VALUES(10,'2026-11-07T02:06:09.784064+00:00','totals_consensus_ev','34d1239837076925588c448f5db98e56','86c4ec3dd7dddf537989c6702ed7d1ddb3deef946fb0d3fb7c0d2efbbcd020e1');
INSERT INTO "backtest_trials" VALUES(11,'2026-11-07T02:28:44.026003+00:00','elo','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(12,'2026-11-07T02:28:44.026003+00:00','poisson','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(13,'2026-11-07T02:28:44.026003+00:00','dixon_coles','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(14,'2026-11-07T02:28:44.026003+00:00','lightgbm','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(15,'2026-11-07T02:28:44.026003+00:00','blend_elo','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(16,'2026-11-07T02:28:44.026003+00:00','blend_dixon_coles','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(17,'2026-11-07T02:28:44.026003+00:00','consensus_ev','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(18,'2026-11-07T02:28:44.026003+00:00','totals_poisson','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(19,'2026-11-07T02:28:44.026003+00:00','totals_dixon_coles','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(20,'2026-11-07T02:28:44.026003+00:00','totals_consensus_ev','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(21,'2026-11-07T03:20:11.472257+00:00','elo','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(22,'2026-11-07T03:20:11.472257+00:00','poisson','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(23,'2026-11-07T03:20:11.472257+00:00','dixon_coles','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(24,'2026-11-07T03:20:11.472257+00:00','lightgbm','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(25,'2026-11-07T03:20:11.472257+00:00','blend_elo','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(26,'2026-11-07T03:20:11.472257+00:00','blend_dixon_coles','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(27,'2026-11-07T03:20:11.472257+00:00','consensus_ev','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(28,'2026-11-07T03:20:11.472257+00:00','totals_poisson','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(29,'2026-11-07T03:20:11.472257+00:00','totals_dixon_coles','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(30,'2026-11-07T03:20:11.472257+00:00','totals_consensus_ev','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(31,'2026-11-07T03:31:53.468991+00:00','elo','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(32,'2026-11-07T03:31:53.468991+00:00','poisson','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(33,'2026-11-07T03:31:53.468991+00:00','dixon_coles','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(34,'2026-11-07T03:31:53.468991+00:00','lightgbm','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(35,'2026-11-07T03:31:53.468991+00:00','blend_elo','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(36,'2026-11-07T03:31:53.468991+00:00','blend_dixon_coles','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(37,'2026-11-07T03:31:53.468991+00:00','consensus_ev','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(38,'2026-11-07T03:31:53.468991+00:00','totals_poisson','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(39,'2026-11-07T03:31:53.468991+00:00','totals_dixon_coles','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
INSERT INTO "backtest_trials" VALUES(40,'2026-11-07T03:31:53.468991+00:00','totals_consensus_ev','34d1239837076925588c448f5db98e56','993de33831d10561470755570ffb04f17db4fb444542fa042f5a7a876099360f');
CREATE TABLE bet_closing_lines (
    bet_id        INTEGER PRIMARY KEY REFERENCES paper_bets(bet_id),
    closing_price TEXT NOT NULL,
    closing_fair_probability REAL,
    captured_at   TEXT NOT NULL
);
CREATE TABLE bet_settlement_corrections (
    correction_id INTEGER PRIMARY KEY AUTOINCREMENT,
    bet_id        INTEGER NOT NULL REFERENCES bet_settlements(bet_id),
    result        TEXT NOT NULL CHECK (result IN ('win', 'loss', 'push', 'void')),
    pnl           TEXT NOT NULL,
    reason        TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    corrected_at  TEXT NOT NULL
);
CREATE TABLE bet_settlements (
    bet_id     INTEGER PRIMARY KEY REFERENCES paper_bets(bet_id),
    result     TEXT NOT NULL CHECK (result IN ('win', 'loss', 'push', 'void')),
    pnl        TEXT NOT NULL,
    settled_at TEXT NOT NULL
);
CREATE TABLE events (
    event_id      TEXT PRIMARY KEY,
    sport_key     TEXT NOT NULL,
    commence_time TEXT NOT NULL,
    home_team     TEXT NOT NULL,
    away_team     TEXT NOT NULL
);
INSERT INTO "events" VALUES('6ef39b0fd8839f6e93a3de32523e9807','soccer_epl','2026-11-21T12:30:00+00:00','Manchester City','Fulham');
INSERT INTO "events" VALUES('b8d6ab6ecc8bb356c6335d3f417d0ecf','soccer_epl','2026-11-21T15:00:00+00:00','Aston Villa','Sunderland');
INSERT INTO "events" VALUES('cf68da11fa604c13fc9ef3219fad0314','soccer_epl','2026-11-21T15:00:00+00:00','Bournemouth','Nottingham Forest');
INSERT INTO "events" VALUES('ac6cf70520a83c0949b4003bde53c709','soccer_epl','2026-11-21T15:00:00+00:00','Chelsea','Leeds United');
INSERT INTO "events" VALUES('9f38413bdad666e2d2dfcc574dd12e66','soccer_epl','2026-11-21T15:00:00+00:00','Coventry City','Crystal Palace');
INSERT INTO "events" VALUES('e67ee3a6f93bb90b8aefcf3dd204477c','soccer_epl','2026-11-21T15:00:00+00:00','Tottenham Hotspur','Ipswich Town');
INSERT INTO "events" VALUES('71bf9fe98c3e3be39cd1d059f8d71ae8','soccer_epl','2026-11-21T17:30:00+00:00','Newcastle United','Arsenal');
INSERT INTO "events" VALUES('230a356290e1a358e9dd2f7fa23de3b9','soccer_epl','2026-11-22T14:00:00+00:00','Hull City','Brighton and Hove Albion');
INSERT INTO "events" VALUES('4c08b213ed416e8f41e038f42a42b962','soccer_epl','2026-11-22T16:30:00+00:00','Liverpool','Manchester United');
INSERT INTO "events" VALUES('aa77e2a08a1a003b0bbb62a5f8e8ae42','soccer_epl','2026-11-23T20:00:00+00:00','Brentford','Everton');
INSERT INTO "events" VALUES('40d95e660c301c2d8a5a7a6317017b65','soccer_epl','2026-11-27T20:00:00+00:00','Nottingham Forest','Chelsea');
INSERT INTO "events" VALUES('ab87184803a63f7b679f1d12b01c3271','soccer_epl','2026-11-28T15:00:00+00:00','Manchester United','Brentford');
INSERT INTO "events" VALUES('0bc17a3c7d8153e72b94688960cc603a','soccer_epl','2026-11-28T15:00:00+00:00','Leeds United','Coventry City');
INSERT INTO "events" VALUES('9d23f6ad21946dd258869ebc22236cf0','soccer_epl','2026-11-28T17:30:00+00:00','Ipswich Town','Aston Villa');
INSERT INTO "events" VALUES('f45e9062c2f755b977c98d496c22697b','soccer_epl','2026-11-29T12:00:00+00:00','Everton','Liverpool');
INSERT INTO "events" VALUES('56ea91809ff11d3a67557a21b3371cb9','soccer_epl','2026-11-29T14:05:00+00:00','Fulham','Bournemouth');
INSERT INTO "events" VALUES('e9c2b74ecaafd494e3b2d8521b52216a','soccer_epl','2026-11-29T14:05:00+00:00','Brighton and Hove Albion','Newcastle United');
INSERT INTO "events" VALUES('e12585885a7f135127f276b7f1ecdf89','soccer_epl','2026-11-29T14:05:00+00:00','Crystal Palace','Hull City');
INSERT INTO "events" VALUES('09bb0ba9a9025d64fed410375c0c8f80','soccer_epl','2026-11-29T14:05:00+00:00','Sunderland','Tottenham Hotspur');
INSERT INTO "events" VALUES('d20ede55e54ed7b55fdc36ca373727c0','soccer_epl','2026-11-29T16:30:00+00:00','Arsenal','Manchester City');
INSERT INTO "events" VALUES('dcee36f9b8a9989972b6d4ddde76c4c7','soccer_spain_la_liga','2026-11-20T20:00:00+00:00','Athletic Bilbao','Espanyol');
INSERT INTO "events" VALUES('9881e56a732493272e688663b26cd37f','soccer_spain_la_liga','2026-11-21T13:00:00+00:00','Alavés','Deportivo La Coruña');
INSERT INTO "events" VALUES('ebe638278f4d70eaf211ad5be9795fa0','soccer_spain_la_liga','2026-11-21T15:15:00+00:00','Rayo Vallecano','Valencia');
INSERT INTO "events" VALUES('1bb4951d418dcb641c608e085b87a1c3','soccer_spain_la_liga','2026-11-21T17:30:00+00:00','Sevilla','Real Betis');
INSERT INTO "events" VALUES('90af957b2f622a5cf805e60b151c54b9','soccer_spain_la_liga','2026-11-21T20:00:00+00:00','Real Madrid','Celta Vigo');
INSERT INTO "events" VALUES('214a79b6e08dbe3f508844936158c038','soccer_spain_la_liga','2026-11-22T13:00:00+00:00','Barcelona','Villarreal');
INSERT INTO "events" VALUES('9718f9ea901236855faf57f77a0bd5b3','soccer_spain_la_liga','2026-11-22T15:15:00+00:00','Real Racing Club de Santander','Real Sociedad');
INSERT INTO "events" VALUES('893268e5503c4e58fbf137e4b5db7e93','soccer_spain_la_liga','2026-11-22T17:30:00+00:00','CA Osasuna','Málaga');
INSERT INTO "events" VALUES('7a62fe738bd20cfff6027c52fec05d51','soccer_spain_la_liga','2026-11-22T20:00:00+00:00','Getafe','Atlético Madrid');
INSERT INTO "events" VALUES('afae1c9d986e4ab2200dc9bd44b6b6c4','soccer_spain_la_liga','2026-11-23T20:00:00+00:00','Levante','Elche CF');
INSERT INTO "events" VALUES('80c92a163a81b69fef76530221e2edd0','soccer_spain_la_liga','2026-11-27T20:00:00+00:00','Levante','Real Racing Club de Santander');
INSERT INTO "events" VALUES('c81520b9a9794749cfdab57f89bdeb16','soccer_spain_la_liga','2026-11-28T13:00:00+00:00','Real Betis','Rayo Vallecano');
INSERT INTO "events" VALUES('33d92dabbd2606dfe9d31058f7b20cc8','soccer_spain_la_liga','2026-11-28T15:15:00+00:00','Málaga','Athletic Bilbao');
INSERT INTO "events" VALUES('40236ab976955345ebd1edb72abf6b22','soccer_spain_la_liga','2026-11-28T17:30:00+00:00','Elche CF','Atlético Madrid');
INSERT INTO "events" VALUES('c99772cba1418e72f2eded26e4afeb59','soccer_spain_la_liga','2026-11-28T20:00:00+00:00','Real Madrid','Alavés');
INSERT INTO "events" VALUES('1ab9541320cecbe9f043565fd4a141e0','soccer_spain_la_liga','2026-11-29T13:00:00+00:00','Valencia','CA Osasuna');
INSERT INTO "events" VALUES('69fc06d019491be2aa1bf69b8f8041e3','soccer_spain_la_liga','2026-11-29T15:15:00+00:00','Deportivo La Coruña','Barcelona');
INSERT INTO "events" VALUES('20c78c2ef75c4a6d7f4af81dd32e97cd','soccer_spain_la_liga','2026-11-29T17:30:00+00:00','Celta Vigo','Villarreal');
INSERT INTO "events" VALUES('f892ea6d5eca105c36ca9468b12857f2','soccer_spain_la_liga','2026-11-29T20:00:00+00:00','Real Sociedad','Sevilla');
INSERT INTO "events" VALUES('b648a7246af1d3a839b0fcd212849a7c','soccer_spain_la_liga','2026-11-30T20:00:00+00:00','Espanyol','Getafe');
INSERT INTO "events" VALUES('cae480fb1195f0032554a268cb80eb44','soccer_germany_bundesliga','2026-11-20T19:30:00+00:00','Bayern Munich','1. FC Köln');
INSERT INTO "events" VALUES('c24cf629b4eaf0ebc4ca2c5beb73747c','soccer_germany_bundesliga','2026-11-21T14:30:00+00:00','Bayer Leverkusen','SC Paderborn');
INSERT INTO "events" VALUES('577976c4b042018534e14db9ce579cf6','soccer_germany_bundesliga','2026-11-21T14:30:00+00:00','Borussia Monchengladbach','Borussia Dortmund');
INSERT INTO "events" VALUES('d0128b7d64e40ca3f1ae1b288b47117a','soccer_germany_bundesliga','2026-11-21T14:30:00+00:00','Eintracht Frankfurt','TSG Hoffenheim');
INSERT INTO "events" VALUES('c8bcd407a7b987234c72c62ec37246ef','soccer_germany_bundesliga','2026-11-21T14:30:00+00:00','Elversberg','SC Freiburg');
INSERT INTO "events" VALUES('ca93df81e976fbe345a6175bb24e3f19','soccer_germany_bundesliga','2026-11-21T14:30:00+00:00','Union Berlin','RB Leipzig');
INSERT INTO "events" VALUES('67846fc0359aeff2d0b6f3f8a2a674f4','soccer_germany_bundesliga','2026-11-21T17:30:00+00:00','FC Schalke 04','VfB Stuttgart');
INSERT INTO "events" VALUES('4c2262eccc903b9b1792325d09451c0a','soccer_germany_bundesliga','2026-11-22T14:30:00+00:00','Augsburg','FSV Mainz 05');
INSERT INTO "events" VALUES('9a214142c9b31ad8233dccad53f75d6d','soccer_germany_bundesliga','2026-11-22T16:30:00+00:00','Werder Bremen','Hamburger SV');
INSERT INTO "events" VALUES('698f4a7967ead89e10205a68ceb4bda4','soccer_germany_bundesliga','2026-11-27T19:30:00+00:00','Werder Bremen','Borussia Monchengladbach');
INSERT INTO "events" VALUES('2c30e2ebaf6c30aaa4e3fb56cffa6a29','soccer_germany_bundesliga','2026-11-28T14:30:00+00:00','1. FC Köln','Elversberg');
INSERT INTO "events" VALUES('3b025a029f51fbeb9580a178d0612f50','soccer_germany_bundesliga','2026-11-28T14:30:00+00:00','Hamburger SV','Bayern Munich');
INSERT INTO "events" VALUES('f84a9da7eedd0ca11a28a1a7a8edddc7','soccer_germany_bundesliga','2026-11-28T14:30:00+00:00','SC Paderborn','FC Schalke 04');
INSERT INTO "events" VALUES('365e1a00908ab1cd5a51a53ede2b86b2','soccer_germany_bundesliga','2026-11-28T14:30:00+00:00','FSV Mainz 05','Union Berlin');
INSERT INTO "events" VALUES('5d838190a8f5932d7fcfbcc26bacdd9c','soccer_germany_bundesliga','2026-11-28T17:30:00+00:00','VfB Stuttgart','Eintracht Frankfurt');
INSERT INTO "events" VALUES('2aa9aa95157eb36fed45135c995cdd80','soccer_germany_bundesliga','2026-11-29T14:30:00+00:00','SC Freiburg','RB Leipzig');
INSERT INTO "events" VALUES('98dc79e39433bb4c59bf9753e35a5cdf','soccer_germany_bundesliga','2026-11-29T16:30:00+00:00','TSG Hoffenheim','Augsburg');
INSERT INTO "events" VALUES('98415e21c147d701bd81e70b1af0f3a7','soccer_germany_bundesliga','2026-11-29T18:30:00+00:00','Borussia Dortmund','Bayer Leverkusen');
INSERT INTO "events" VALUES('9e8d72c6c27c1667be7b88416a36ca80','soccer_italy_serie_a','2026-11-21T14:00:00+00:00','Como','Cagliari');
INSERT INTO "events" VALUES('bf921a2780e2a25201da8a3bfece84c4','soccer_italy_serie_a','2026-11-21T14:00:00+00:00','Lazio','Lecce');
INSERT INTO "events" VALUES('cb513fd9869c9aa6ce506bb499bcd48b','soccer_italy_serie_a','2026-11-21T17:00:00+00:00','Parma','AS Roma');
INSERT INTO "events" VALUES('e59809eb38340e3bca323cef070dfd34','soccer_italy_serie_a','2026-11-21T19:45:00+00:00','Napoli','Torino');
INSERT INTO "events" VALUES('be2fcabc408be29ca01ce92ab266f8b7','soccer_italy_serie_a','2026-11-22T11:30:00+00:00','Juventus','Venezia');
INSERT INTO "events" VALUES('5bc13c44b33981f3185400163388267e','soccer_italy_serie_a','2026-11-22T14:00:00+00:00','Bologna','Udinese');
INSERT INTO "events" VALUES('76d4698a8417f32cb059f14a469939f3','soccer_italy_serie_a','2026-11-22T14:00:00+00:00','Sassuolo','Genoa');
INSERT INTO "events" VALUES('5faf836ce6c0fd72af5d1fe258c63bc6','soccer_italy_serie_a','2026-11-22T17:00:00+00:00','AC Milan','Frosinone');
INSERT INTO "events" VALUES('e22f82b10fe71d230248b88fef87e58f','soccer_italy_serie_a','2026-11-22T19:45:00+00:00','Atalanta BC','Inter Milan');
INSERT INTO "events" VALUES('99776445d5a5f4ed008f9a6d6a1495b7','soccer_italy_serie_a','2026-11-23T19:45:00+00:00','Monza','Fiorentina');
INSERT INTO "events" VALUES('e9a663f13e7503c0ac20a54804338b60','soccer_italy_serie_a','2026-11-27T19:45:00+00:00','Venezia','Bologna');
INSERT INTO "events" VALUES('af3432ca724da03d38f0ff4e62045e4c','soccer_italy_serie_a','2026-11-28T14:00:00+00:00','Frosinone','Parma');
INSERT INTO "events" VALUES('aec86b479e922f437ba228b9a9d74da1','soccer_italy_serie_a','2026-11-28T17:00:00+00:00','Torino','Lazio');
INSERT INTO "events" VALUES('f128c19fa7af43e30dbe3c373e7bc27e','soccer_italy_serie_a','2026-11-28T19:45:00+00:00','Inter Milan','Genoa');
INSERT INTO "events" VALUES('d3d47b94324eb7cde85bd93993437d1c','soccer_italy_serie_a','2026-11-29T11:30:00+00:00','Udinese','Fiorentina');
INSERT INTO "events" VALUES('dc63586a1b1d938a461d71bf5b36d982','soccer_italy_serie_a','2026-11-29T14:00:00+00:00','Sassuolo','Napoli');
INSERT INTO "events" VALUES('c979bd4559d2d81a8e2fe8f2d4aec376','soccer_italy_serie_a','2026-11-29T17:00:00+00:00','AS Roma','Monza');
INSERT INTO "events" VALUES('3876ad367184af2f8fc04a544fc894aa','soccer_italy_serie_a','2026-11-29T19:45:00+00:00','Como','Juventus');
INSERT INTO "events" VALUES('f1d2a6064d1452074570bbc656d36a20','soccer_italy_serie_a','2026-11-30T17:30:00+00:00','Lecce','Atalanta BC');
INSERT INTO "events" VALUES('3d57da6bdb20b65145bc2479ee5f2ae7','soccer_italy_serie_a','2026-11-30T19:45:00+00:00','Cagliari','AC Milan');
INSERT INTO "events" VALUES('5dcc9d2b0da87770a4f49e924275be39','soccer_france_ligue_one','2026-11-20T19:45:00+00:00','Troyes','Le Havre');
INSERT INTO "events" VALUES('651c1847b5cdcc85e60a140edd2282c4','soccer_france_ligue_one','2026-11-21T16:15:00+00:00','Nice','Paris Saint Germain');
INSERT INTO "events" VALUES('9130b46991ab991f808daf307f004469','soccer_france_ligue_one','2026-11-21T19:45:00+00:00','AS Monaco','Auxerre');
INSERT INTO "events" VALUES('4d6dd3defbbe20fa24b719f9fcdbf280','soccer_france_ligue_one','2026-11-21T19:45:00+00:00','Strasbourg','Brest');
INSERT INTO "events" VALUES('d2113ca19873218496f8b2fe6c7e7c41','soccer_france_ligue_one','2026-11-21T19:45:00+00:00','Lille','Lyon');
INSERT INTO "events" VALUES('13ac2151b9f6893cedb7f509e64eb070','soccer_france_ligue_one','2026-11-21T19:45:00+00:00','RC Lens','Toulouse');
INSERT INTO "events" VALUES('9e5d4a91e379ddffa179b02bf9e09530','soccer_france_ligue_one','2026-11-22T14:00:00+00:00','Paris FC','Angers');
INSERT INTO "events" VALUES('8e6ee05b6ac28dc2357f72b9f5a0643e','soccer_france_ligue_one','2026-11-22T16:15:00+00:00','Lorient','Rennes');
INSERT INTO "events" VALUES('98fae24771271c96d5dd364e535405d2','soccer_france_ligue_one','2026-11-22T19:45:00+00:00','Marseille','Le Mans FC');
INSERT INTO "events" VALUES('02ff879cf54f6d1fec2664efee0431db','soccer_france_ligue_one','2026-11-27T19:45:00+00:00','Brest','Paris FC');
INSERT INTO "events" VALUES('24b99950496c624f7124922fc1bda8bd','soccer_france_ligue_one','2026-11-28T16:15:00+00:00','Angers','RC Lens');
INSERT INTO "events" VALUES('f96c1137c9d3f7e2e691275a2988fa1d','soccer_france_ligue_one','2026-11-28T19:45:00+00:00','Le Havre','Strasbourg');
INSERT INTO "events" VALUES('aaa86a483888836242da663a46957894','soccer_france_ligue_one','2026-11-28T19:45:00+00:00','Le Mans FC','Lille');
INSERT INTO "events" VALUES('12002f6f804a122db48271ff05be03c0','soccer_france_ligue_one','2026-11-28T19:45:00+00:00','Paris Saint Germain','Lorient');
INSERT INTO "events" VALUES('e9a1243fbfbc6f58d0e0522eb07ea9a1','soccer_france_ligue_one','2026-11-28T19:45:00+00:00','Nice','Troyes');
INSERT INTO "events" VALUES('a370db12aaff183a94f8e9a6acb6d4c9','soccer_france_ligue_one','2026-11-29T14:00:00+00:00','Auxerre','Marseille');
INSERT INTO "events" VALUES('71c08940a73e9f42d503449f052a1bdf','soccer_france_ligue_one','2026-11-29T16:15:00+00:00','Toulouse','Rennes');
INSERT INTO "events" VALUES('ca8aa566e27e1d05b47e8151b2066f9a','soccer_france_ligue_one','2026-11-29T19:45:00+00:00','Lyon','AS Monaco');
INSERT INTO "events" VALUES('e422af92d1fc06c0a330838c1c2f2e08','soccer_uefa_champs_league','2026-11-24T17:45:00+00:00','Galatasaray','Aston Villa');
INSERT INTO "events" VALUES('50b80f3ebd38bf63663b11ae0afc575b','soccer_uefa_champs_league','2026-11-24T17:45:00+00:00','Bodø/Glimt','LASK');
INSERT INTO "events" VALUES('ba719e378ac366262013bdb51a06aa6f','soccer_uefa_champs_league','2026-11-24T20:00:00+00:00','Como','AEK Athens');
INSERT INTO "events" VALUES('aee4e3c225603397ab52de3d066b566b','soccer_uefa_champs_league','2026-11-24T20:00:00+00:00','Arsenal','Borussia Dortmund');
INSERT INTO "events" VALUES('9a2ebad454db4ab3d53b89e96c79847a','soccer_uefa_champs_league','2026-11-24T20:00:00+00:00','Feyenoord','Porto');
INSERT INTO "events" VALUES('b9f00a4d399ec661e733857c9d5fb2dc','soccer_uefa_champs_league','2026-11-24T20:00:00+00:00','Manchester City','Napoli');
INSERT INTO "events" VALUES('3fb5e4a792cf34a0459efcb79a11a785','soccer_uefa_champs_league','2026-11-24T20:00:00+00:00','Real Madrid','PSV Eindhoven');
INSERT INTO "events" VALUES('aea973c122c91837c15e066c757c747f','soccer_uefa_champs_league','2026-11-24T20:00:00+00:00','RB Leipzig','RC Lens');
INSERT INTO "events" VALUES('8e93849b4c1ccbf1c207836d5c470150','soccer_uefa_champs_league','2026-11-24T20:00:00+00:00','ŠK Slovan Bratislava','Real Betis');
INSERT INTO "events" VALUES('e6fa007f93e0cef004be920f96ee95ba','soccer_uefa_champs_league','2026-11-25T17:45:00+00:00','Sabah FK','Barcelona');
INSERT INTO "events" VALUES('a7c87fac9e9cbcfc02ad0e0b29ca89e2','soccer_uefa_champs_league','2026-11-25T17:45:00+00:00','Slavia Praha','Villarreal');
INSERT INTO "events" VALUES('14007bc0605bce3bd164b132254ba24c','soccer_uefa_champs_league','2026-11-25T20:00:00+00:00','Paris Saint Germain','AS Roma');
INSERT INTO "events" VALUES('b1af6789fe6db7aab18a2945ce56f035','soccer_uefa_champs_league','2026-11-25T20:00:00+00:00','Atlético Madrid','Viking FK');
INSERT INTO "events" VALUES('0ee2cfddf20153779cd2cc3e1f1f879f','soccer_uefa_champs_league','2026-11-25T20:00:00+00:00','Lille','Bayern Munich');
INSERT INTO "events" VALUES('99459b90f3e732106e09585bf94b36b4','soccer_uefa_champs_league','2026-11-25T20:00:00+00:00','Club Brugge','Liverpool');
INSERT INTO "events" VALUES('49c66d76bc4085e63a181179cc47ef4d','soccer_uefa_champs_league','2026-11-25T20:00:00+00:00','Shakhtar Donetsk','Fenerbahce');
INSERT INTO "events" VALUES('e7e64568f6af00d395a3fdfc27de8ae3','soccer_uefa_champs_league','2026-11-25T20:00:00+00:00','Inter Milan','VfB Stuttgart');
INSERT INTO "events" VALUES('01a61442fe04f8751b62eb251f234079','soccer_uefa_champs_league','2026-11-25T20:00:00+00:00','Sporting Lisbon','Manchester United');
CREATE TABLE model_gate_results (
    gate_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    evaluated_at TEXT NOT NULL,
    model_name   TEXT NOT NULL,
    passed       INTEGER NOT NULL CHECK (passed IN (0, 1)),
    report_json  TEXT NOT NULL
);
INSERT INTO "model_gate_results" VALUES(1,'2026-11-07T02:15:01.688786+00:00','elo',0,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 0.9841347406027601, "constant_log_loss": 1.07748708053241, "market_log_loss": 0.9586044433166429, "beats_market_log_loss": false, "brier": 0.5869525516999122, "ece": 0.00795866796080698, "folds": {"2023": {"log_loss": 0.9792646725274479, "constant": 1.0771438973159528}, "2024": {"log_loss": 0.9890048086780718, "constant": 1.0778302637488753}}, "betting": {"strategy": "elo", "n_bets": 459, "flagged_zero_stake": 2383, "total_staked": "707.00", "pnl": "-80.9900", "roi": -0.11455445544554456, "roi_90ci": [-0.21315395095367848, -0.008974540311173979], "roi_at_2pct_slippage": -0.13226336633663366, "final_bankroll": "19.0100", "max_drawdown": 0.8106573705179283, "avg_clv": -0.04566992143924713, "clv_beat_rate": 0.2679738562091503, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 3504, "flagged_zero_stake": 0, "total_staked": "3504.00", "pnl": "-55.9100", "roi": -0.015956050228310502, "roi_90ci": [-0.04292808219178082, 0.008929794520547945], "roi_at_2pct_slippage": -0.03563692922374429, "final_bankroll": "44.0900", "max_drawdown": 0.6951948161238745, "avg_clv": -0.030502228410875, "clv_beat_rate": 0.3167808219178082, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 459, "mean": -0.04566992143924713, "t": -11.186234807592065, "p_value": 1.0, "alpha": 0.005, "trials": 10}}');
INSERT INTO "model_gate_results" VALUES(2,'2026-11-07T02:15:01.688786+00:00','poisson',0,'{"checks": {"beats_constant_log_loss": false, "beats_constant_majority_folds": false, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 1.09449343143661, "constant_log_loss": 1.07748708053241, "market_log_loss": 0.9586044433166429, "beats_market_log_loss": false, "brier": 0.6052445901484498, "ece": 0.03372160634570099, "folds": {"2023": {"log_loss": 1.0815070704589473, "constant": 1.0771438973159528}, "2024": {"log_loss": 1.1074797924142696, "constant": 1.0778302637488753}}, "betting": {"strategy": "poisson", "n_bets": 195, "flagged_zero_stake": 3049, "total_staked": "400.50", "pnl": "-80.3850", "roi": -0.20071161048689137, "roi_90ci": [-0.36681404421326397, -0.034922155688622766], "roi_at_2pct_slippage": -0.21669737827715355, "final_bankroll": "19.6150", "max_drawdown": 0.8243327959878202, "avg_clv": -0.03650092547856573, "clv_beat_rate": 0.28717948717948716, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 3504, "flagged_zero_stake": 0, "total_staked": "3504.00", "pnl": "-55.9100", "roi": -0.015956050228310502, "roi_90ci": [-0.04292808219178082, 0.008929794520547945], "roi_at_2pct_slippage": -0.03563692922374429, "final_bankroll": "44.0900", "max_drawdown": 0.6951948161238745, "avg_clv": -0.030502228410875, "clv_beat_rate": 0.3167808219178082, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 195, "mean": -0.03650092547856573, "t": -5.810940371599962, "p_value": 0.9999999874343312, "alpha": 0.005, "trials": 10}}');
INSERT INTO "model_gate_results" VALUES(3,'2026-11-07T02:15:01.688786+00:00','dixon_coles',0,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 1.014275540956886, "constant_log_loss": 1.07748708053241, "market_log_loss": 0.9586044433166429, "beats_market_log_loss": false, "brier": 0.5994402371450732, "ece": 0.020496258499934493, "folds": {"2023": {"log_loss": 1.0010014765581061, "constant": 1.0771438973159528}, "2024": {"log_loss": 1.027549605355669, "constant": 1.0778302637488753}}, "betting": {"strategy": "dixon_coles", "n_bets": 156, "flagged_zero_stake": 2887, "total_staked": "252.00", "pnl": "-80.8600", "roi": -0.32087301587301587, "roi_90ci": [-0.48329365079365083, -0.13862527716186251], "roi_at_2pct_slippage": -0.33445555555555556, "final_bankroll": "19.1400", "max_drawdown": 0.8138946959015995, "avg_clv": -0.03814453836778063, "clv_beat_rate": 0.2564102564102564, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 3504, "flagged_zero_stake": 0, "total_staked": "3504.00", "pnl": "-55.9100", "roi": -0.015956050228310502, "roi_90ci": [-0.04292808219178082, 0.008929794520547945], "roi_at_2pct_slippage": -0.03563692922374429, "final_bankroll": "44.0900", "max_drawdown": 0.6951948161238745, "avg_clv": -0.030502228410875, "clv_beat_rate": 0.3167808219178082, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 156, "mean": -0.03814453836778063, "t": -6.184316974754238, "p_value": 0.9999999973489725, "alpha": 0.005, "trials": 10}}');
INSERT INTO "model_gate_results" VALUES(4,'2026-11-07T02:15:01.688786+00:00','lightgbm',0,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 0.9915042366599742, "constant_log_loss": 1.07748708053241, "market_log_loss": 0.9586044433166429, "beats_market_log_loss": false, "brier": 0.5908019370973573, "ece": 0.012618818947423496, "folds": {"2023": {"log_loss": 0.9848422148678406, "constant": 1.0771438973159528}, "2024": {"log_loss": 0.9981662584521038, "constant": 1.0778302637488753}}, "betting": {"strategy": "lightgbm", "n_bets": 390, "flagged_zero_stake": 2762, "total_staked": "689.00", "pnl": "-82.9450", "roi": -0.12038461538461538, "roi_90ci": [-0.247886925795053, 0.007288609364081064], "roi_at_2pct_slippage": -0.13797692307692308, "final_bankroll": "17.0550", "max_drawdown": 0.8415699024616814, "avg_clv": -0.04149173040039205, "clv_beat_rate": 0.27692307692307694, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 3504, "flagged_zero_stake": 0, "total_staked": "3504.00", "pnl": "-55.9100", "roi": -0.015956050228310502, "roi_90ci": [-0.04292808219178082, 0.008929794520547945], "roi_at_2pct_slippage": -0.03563692922374429, "final_bankroll": "44.0900", "max_drawdown": 0.6951948161238745, "avg_clv": -0.030502228410875, "clv_beat_rate": 0.3167808219178082, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 390, "mean": -0.04149173040039205, "t": -9.623181322244712, "p_value": 1.0, "alpha": 0.005, "trials": 10}}');
INSERT INTO "model_gate_results" VALUES(5,'2026-11-07T02:15:01.688786+00:00','blend_elo',0,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": true, "clv_significant": false, "beats_naive_betting_roi": true}, "synthetic_data": false, "log_loss": 0.9583496192099967, "constant_log_loss": 1.07748708053241, "market_log_loss": 0.9586044433166429, "beats_market_log_loss": true, "brier": 0.5696406984621649, "ece": 0.00888681891227685, "folds": {"2023": {"log_loss": 0.9536739663220701, "constant": 1.0771438973159528}, "2024": {"log_loss": 0.9630252720979211, "constant": 1.0778302637488753}}, "betting": {"strategy": "blend_elo", "n_bets": 154, "flagged_zero_stake": 76, "total_staked": "260.00", "pnl": "19.4650", "roi": 0.07486538461538461, "roi_90ci": [-0.014456721915285449, 0.15606741573033708], "roi_at_2pct_slippage": 0.05336807692307692, "final_bankroll": "119.4650", "max_drawdown": 0.07983701249272378, "avg_clv": 0.0020591492246659674, "clv_beat_rate": 0.551948051948052, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 3504, "flagged_zero_stake": 0, "total_staked": "3504.00", "pnl": "-55.9100", "roi": -0.015956050228310502, "roi_90ci": [-0.04292808219178082, 0.008929794520547945], "roi_at_2pct_slippage": -0.03563692922374429, "final_bankroll": "44.0900", "max_drawdown": 0.6951948161238745, "avg_clv": -0.030502228410875, "clv_beat_rate": 0.3167808219178082, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 154, "mean": 0.0020591492246659674, "t": 0.5929984334036494, "p_value": 0.2770288574845381, "alpha": 0.005, "trials": 10}}');
INSERT INTO "model_gate_results" VALUES(6,'2026-11-07T02:15:01.688786+00:00','blend_dixon_coles',0,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": true, "clv_significant": false, "beats_naive_betting_roi": true}, "synthetic_data": false, "log_loss": 0.9583495229804065, "constant_log_loss": 1.07748708053241, "market_log_loss": 0.9586044433166429, "beats_market_log_loss": true, "brier": 0.5696406392035401, "ece": 0.008886834740985545, "folds": {"2023": {"log_loss": 0.9536737799596335, "constant": 1.0771438973159528}, "2024": {"log_loss": 0.9630252660011763, "constant": 1.0778302637488753}}, "betting": {"strategy": "blend_dixon_coles", "n_bets": 154, "flagged_zero_stake": 76, "total_staked": "259.50", "pnl": "19.9650", "roi": 0.0769364161849711, "roi_90ci": [-0.012941176470588235, 0.15934944237918217], "roi_at_2pct_slippage": 0.05539768786127167, "final_bankroll": "119.9650", "max_drawdown": 0.07983701249272378, "avg_clv": 0.0020591492246659674, "clv_beat_rate": 0.551948051948052, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 3504, "flagged_zero_stake": 0, "total_staked": "3504.00", "pnl": "-55.9100", "roi": -0.015956050228310502, "roi_90ci": [-0.04292808219178082, 0.008929794520547945], "roi_at_2pct_slippage": -0.03563692922374429, "final_bankroll": "44.0900", "max_drawdown": 0.6951948161238745, "avg_clv": -0.030502228410875, "clv_beat_rate": 0.3167808219178082, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 154, "mean": 0.0020591492246659674, "t": 0.5929984334036494, "p_value": 0.2770288574845381, "alpha": 0.005, "trials": 10}}');
INSERT INTO "model_gate_results" VALUES(7,'2026-11-07T02:15:01.688786+00:00','consensus_ev',0,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": false, "positive_clv": true, "clv_significant": false, "beats_naive_betting_roi": true}, "synthetic_data": false, "log_loss": 0.9586044433166429, "constant_log_loss": 1.07748708053241, "market_log_loss": 0.9586044433166429, "beats_market_log_loss": null, "brier": 0.5696691277153045, "ece": 0.009141983518805831, "folds": {"2023": {"log_loss": 0.9542083542349581, "constant": 1.0771438973159528}, "2024": {"log_loss": 0.9630005323983253, "constant": 1.0778302637488753}}, "betting": {"strategy": "consensus_ev", "n_bets": 3, "flagged_zero_stake": 128, "total_staked": "4.00", "pnl": "1.6000", "roi": 0.4, "roi_90ci": [0.385, 0.41500000000000004], "roi_at_2pct_slippage": 0.372, "final_bankroll": "101.6000", "max_drawdown": 0.0, "avg_clv": 0.04388184593815211, "clv_beat_rate": 1.0, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 3504, "flagged_zero_stake": 0, "total_staked": "3504.00", "pnl": "-55.9100", "roi": -0.015956050228310502, "roi_90ci": [-0.04292808219178082, 0.008929794520547945], "roi_at_2pct_slippage": -0.03563692922374429, "final_bankroll": "44.0900", "max_drawdown": 0.6951948161238745, "avg_clv": -0.030502228410875, "clv_beat_rate": 0.3167808219178082, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 3, "mean": 0.04388184593815211, "t": 3.0060775242497457, "p_value": 0.04756681076319122, "alpha": 0.005, "trials": 10}}');
INSERT INTO "model_gate_results" VALUES(8,'2026-11-07T02:15:01.688786+00:00','totals_poisson',0,'{"checks": {"beats_constant_log_loss": false, "beats_constant_majority_folds": false, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 0.7216419714287774, "constant_log_loss": 0.6905712892992101, "market_log_loss": 0.6669185473990059, "beats_market_log_loss": false, "brier": 0.2552178639407642, "ece": 0.08733058705387879, "folds": {"2023": {"log_loss": 0.7283964183372931, "constant": 0.6898068191905394}, "2024": {"log_loss": 0.7149031147035474, "constant": 0.6913339949067644}}, "betting": {"strategy": "totals_poisson", "n_bets": 279, "flagged_zero_stake": 2811, "total_staked": "844.00", "pnl": "-80.4300", "roi": -0.09529620853080568, "roi_90ci": [-0.20821846553966192, 0.02215021199273168], "roi_at_2pct_slippage": -0.11339028436018957, "final_bankroll": "19.5700", "max_drawdown": 0.8902380885610925, "avg_clv": -0.01452866255923543, "clv_beat_rate": 0.4050179211469534, "ruined": false}, "baseline_betting": {"strategy": "totals_favourite_flat", "n_bets": 3462, "flagged_zero_stake": 0, "total_staked": "4980.50", "pnl": "38.6100", "roi": 0.007752233711474751, "roi_90ci": [-0.01638863796045368, 0.03231346269253851], "roi_at_2pct_slippage": -0.012402810962754744, "final_bankroll": "138.6100", "max_drawdown": 0.43509154944081724, "avg_clv": -0.010073168613251632, "clv_beat_rate": 0.4289428076256499, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 279, "mean": -0.01452866255923543, "t": -3.9371010673203823, "p_value": 0.9999478452121048, "alpha": 0.005, "trials": 10}}');
INSERT INTO "model_gate_results" VALUES(9,'2026-11-07T02:15:01.688786+00:00','totals_dixon_coles',0,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": false, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 0.6877191562674043, "constant_log_loss": 0.6905712892992101, "market_log_loss": 0.6669185473990059, "beats_market_log_loss": false, "brier": 0.2462094946380816, "ece": 0.05602509278792798, "folds": {"2023": {"log_loss": 0.6823070132136345, "constant": 0.6898068191905394}, "2024": {"log_loss": 0.6931188073579801, "constant": 0.6913339949067644}}, "betting": {"strategy": "totals_dixon_coles", "n_bets": 1319, "flagged_zero_stake": 1608, "total_staked": "3114.00", "pnl": "-81.7800", "roi": -0.026262042389210018, "roi_90ci": [-0.07782880658436214, 0.02226484751203852], "roi_at_2pct_slippage": -0.04573680154142582, "final_bankroll": "18.2200", "max_drawdown": 0.8968669515750148, "avg_clv": -0.012177563051027348, "clv_beat_rate": 0.42987111448066717, "ruined": false}, "baseline_betting": {"strategy": "totals_favourite_flat", "n_bets": 3462, "flagged_zero_stake": 0, "total_staked": "4980.50", "pnl": "38.6100", "roi": 0.007752233711474751, "roi_90ci": [-0.01638863796045368, 0.03231346269253851], "roi_at_2pct_slippage": -0.012402810962754744, "final_bankroll": "138.6100", "max_drawdown": 0.43509154944081724, "avg_clv": -0.010073168613251632, "clv_beat_rate": 0.4289428076256499, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 1319, "mean": -0.012177563051027348, "t": -7.050104562435654, "p_value": 0.9999999999985618, "alpha": 0.005, "trials": 10}}');
INSERT INTO "model_gate_results" VALUES(10,'2026-11-07T02:15:01.688786+00:00','totals_consensus_ev',0,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": false, "positive_clv": true, "clv_significant": true, "beats_naive_betting_roi": true}, "synthetic_data": false, "log_loss": 0.6669185473990059, "constant_log_loss": 0.6905712892992101, "market_log_loss": 0.6669185473990059, "beats_market_log_loss": null, "brier": 0.2371222470453682, "ece": 0.01767044963815589, "folds": {"2023": {"log_loss": 0.6634488005213366, "constant": 0.6898068191905394}, "2024": {"log_loss": 0.6703802856283713, "constant": 0.6913339949067644}}, "betting": {"strategy": "totals_consensus_ev", "n_bets": 22, "flagged_zero_stake": 54, "total_staked": "34.50", "pnl": "14.6050", "roi": 0.42333333333333334, "roi_90ci": [-0.06981132075471698, 0.8491566265060242], "roi_at_2pct_slippage": 0.39486666666666664, "final_bankroll": "114.6050", "max_drawdown": 0.07057064074402954, "avg_clv": 0.12738660198727592, "clv_beat_rate": 0.9090909090909091, "ruined": false}, "baseline_betting": {"strategy": "totals_favourite_flat", "n_bets": 3462, "flagged_zero_stake": 0, "total_staked": "4980.50", "pnl": "38.6100", "roi": 0.007752233711474751, "roi_90ci": [-0.01638863796045368, 0.03231346269253851], "roi_at_2pct_slippage": -0.012402810962754744, "final_bankroll": "138.6100", "max_drawdown": 0.43509154944081724, "avg_clv": -0.010073168613251632, "clv_beat_rate": 0.4289428076256499, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 22, "mean": 0.12738660198727592, "t": 4.549376962814353, "p_value": 8.738207166779585e-05, "alpha": 0.005, "trials": 10}}');
INSERT INTO "model_gate_results" VALUES(11,'2026-11-07T03:57:48.183986+00:00','elo',0,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 0.9839593835362289, "constant_log_loss": 1.0708964124424045, "market_log_loss": 0.9633033674838751, "beats_market_log_loss": false, "brier": 0.5859488221190738, "ece": 0.007889772800194924, "folds": {"2016": {"log_loss": 0.9485831198857612, "constant": 1.0486591740109976}, "2017": {"log_loss": 0.9708690021891409, "constant": 1.0653101817082464}, "2018": {"log_loss": 0.9854150402023367, "constant": 1.0698306763327297}, "2019": {"log_loss": 0.9941314407781543, "constant": 1.0700905866925532}, "2020": {"log_loss": 1.004207169386687, "constant": 1.088584792121575}, "2021": {"log_loss": 0.9973619776477297, "constant": 1.0776110405436936}, "2022": {"log_loss": 0.9905583902498244, "constant": 1.0630571827898585}, "2023": {"log_loss": 0.9763116810356979, "constant": 1.0771866604812261}, "2024": {"log_loss": 0.9885829392314383, "constant": 1.0782152899318844}}, "betting": {"strategy": "elo", "n_bets": 889, "flagged_zero_stake": 12883, "total_staked": "1813.50", "pnl": "-80.0700", "roi": -0.04415219189412738, "roi_90ci": [-0.12430232558139535, 0.04050856676638564], "roi_at_2pct_slippage": -0.06326914805624483, "final_bankroll": "19.9300", "max_drawdown": 0.8632918338649381, "avg_clv": -0.01601781330723208, "clv_beat_rate": 0.40540540540540543, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 8385, "flagged_zero_stake": 0, "total_staked": "12671.50", "pnl": "-98.2600", "roi": -0.007754409501637533, "roi_90ci": [-0.026530312648785904, 0.010544266191325015], "roi_at_2pct_slippage": -0.027599321311604783, "final_bankroll": "1.7400", "max_drawdown": 0.9948558758314856, "avg_clv": -0.012936776182852994, "clv_beat_rate": 0.4242604961832061, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 888, "mean": -0.01601781330723208, "t": -5.530135917855831, "p_value": 0.9999999789486963, "alpha": 0.0025, "trials": 20}}');
INSERT INTO "model_gate_results" VALUES(12,'2026-11-07T03:57:48.183986+00:00','poisson',0,'{"checks": {"beats_constant_log_loss": false, "beats_constant_majority_folds": false, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 1.1451542709541223, "constant_log_loss": 1.0708964124424045, "market_log_loss": 0.9633033674838751, "beats_market_log_loss": false, "brier": 0.6074260827070961, "ece": 0.03789131571574254, "folds": {"2016": {"log_loss": 1.1231395809281448, "constant": 1.0486591740109976}, "2017": {"log_loss": 1.1792204722536443, "constant": 1.0653101817082464}, "2018": {"log_loss": 1.1941802109346744, "constant": 1.0698306763327297}, "2019": {"log_loss": 1.1509121756163863, "constant": 1.0700905866925532}, "2020": {"log_loss": 1.1242522190027036, "constant": 1.088584792121575}, "2021": {"log_loss": 1.1830716373636685, "constant": 1.0776110405436936}, "2022": {"log_loss": 1.158907716466616, "constant": 1.0630571827898585}, "2023": {"log_loss": 1.0815070704589473, "constant": 1.0771866604812261}, "2024": {"log_loss": 1.1074797924142696, "constant": 1.0782152899318844}}, "betting": {"strategy": "poisson", "n_bets": 1499, "flagged_zero_stake": 13789, "total_staked": "3680.50", "pnl": "-81.5750", "roi": -0.02216410813748132, "roi_90ci": [-0.09407261247040252, 0.04862959956709957], "roi_at_2pct_slippage": -0.041720825974731694, "final_bankroll": "18.4250", "max_drawdown": 0.9164209571331368, "avg_clv": -0.011404114175089936, "clv_beat_rate": 0.43028685790527016, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 8385, "flagged_zero_stake": 0, "total_staked": "12671.50", "pnl": "-98.2600", "roi": -0.007754409501637533, "roi_90ci": [-0.026530312648785904, 0.010544266191325015], "roi_at_2pct_slippage": -0.027599321311604783, "final_bankroll": "1.7400", "max_drawdown": 0.9948558758314856, "avg_clv": -0.012936776182852994, "clv_beat_rate": 0.4242604961832061, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 1499, "mean": -0.011404114175089936, "t": -5.204680673269775, "p_value": 0.9999998893633173, "alpha": 0.0025, "trials": 20}}');
INSERT INTO "model_gate_results" VALUES(13,'2026-11-07T03:57:48.183986+00:00','dixon_coles',0,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 1.0094878730452959, "constant_log_loss": 1.0708964124424045, "market_log_loss": 0.9633033674838751, "beats_market_log_loss": false, "brier": 0.5961969749949978, "ece": 0.019276170822569515, "folds": {"2016": {"log_loss": 0.9689567004101378, "constant": 1.0486591740109976}, "2017": {"log_loss": 1.0099878023957698, "constant": 1.0653101817082464}, "2018": {"log_loss": 1.020385725113259, "constant": 1.0698306763327297}, "2019": {"log_loss": 1.0039739811453254, "constant": 1.0700905866925532}, "2020": {"log_loss": 1.0140424876417968, "constant": 1.088584792121575}, "2021": {"log_loss": 1.0250937889466467, "constant": 1.0776110405436936}, "2022": {"log_loss": 1.0144054310423556, "constant": 1.0630571827898585}, "2023": {"log_loss": 1.0010014765581061, "constant": 1.0771866604812261}, "2024": {"log_loss": 1.027549605355669, "constant": 1.0782152899318844}}, "betting": {"strategy": "dixon_coles", "n_bets": 1865, "flagged_zero_stake": 12817, "total_staked": "6909.00", "pnl": "-80.7850", "roi": -0.011692719641047908, "roi_90ci": [-0.07722567439140288, 0.055777154198891246], "roi_at_2pct_slippage": -0.03145886524822695, "final_bankroll": "19.2150", "max_drawdown": 0.9478710272513937, "avg_clv": -0.015757390283063007, "clv_beat_rate": 0.40182403433476394, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 8385, "flagged_zero_stake": 0, "total_staked": "12671.50", "pnl": "-98.2600", "roi": -0.007754409501637533, "roi_90ci": [-0.026530312648785904, 0.010544266191325015], "roi_at_2pct_slippage": -0.027599321311604783, "final_bankroll": "1.7400", "max_drawdown": 0.9948558758314856, "avg_clv": -0.012936776182852994, "clv_beat_rate": 0.4242604961832061, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 1864, "mean": -0.015757390283063007, "t": -7.995323838679824, "p_value": 0.9999999999999989, "alpha": 0.0025, "trials": 20}}');
INSERT INTO "model_gate_results" VALUES(14,'2026-11-07T03:57:48.183986+00:00','lightgbm',0,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 0.9870820010448085, "constant_log_loss": 1.0708964124424045, "market_log_loss": 0.9633033674838751, "beats_market_log_loss": false, "brier": 0.5875205903908723, "ece": 0.008545329409717386, "folds": {"2016": {"log_loss": 0.9573833050608253, "constant": 1.0486591740109976}, "2017": {"log_loss": 0.9754967359972928, "constant": 1.0653101817082464}, "2018": {"log_loss": 0.9866901023393188, "constant": 1.0698306763327297}, "2019": {"log_loss": 0.9948040596768121, "constant": 1.0700905866925532}, "2020": {"log_loss": 1.0093395838412282, "constant": 1.088584792121575}, "2021": {"log_loss": 1.000588965564248, "constant": 1.0776110405436936}, "2022": {"log_loss": 0.9910429212083692, "constant": 1.0630571827898585}, "2023": {"log_loss": 0.9772286336152657, "constant": 1.0771866604812261}, "2024": {"log_loss": 0.9913284821513275, "constant": 1.0782152899318844}}, "betting": {"strategy": "lightgbm", "n_bets": 848, "flagged_zero_stake": 13834, "total_staked": "2341.00", "pnl": "-80.4200", "roi": -0.03435284066638189, "roi_90ci": [-0.1432931995540691, 0.08386015721969384], "roi_at_2pct_slippage": -0.05366578385305425, "final_bankroll": "19.5800", "max_drawdown": 0.9245064774830352, "avg_clv": -0.016654277270211165, "clv_beat_rate": 0.4033018867924528, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 8385, "flagged_zero_stake": 0, "total_staked": "12671.50", "pnl": "-98.2600", "roi": -0.007754409501637533, "roi_90ci": [-0.026530312648785904, 0.010544266191325015], "roi_at_2pct_slippage": -0.027599321311604783, "final_bankroll": "1.7400", "max_drawdown": 0.9948558758314856, "avg_clv": -0.012936776182852994, "clv_beat_rate": 0.4242604961832061, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 848, "mean": -0.016654277270211165, "t": -5.362290967529983, "p_value": 0.9999999469733737, "alpha": 0.0025, "trials": 20}}');
INSERT INTO "model_gate_results" VALUES(15,'2026-11-07T03:57:48.183986+00:00','blend_elo',1,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": true, "clv_significant": true, "beats_naive_betting_roi": true}, "synthetic_data": false, "log_loss": 0.9633627311717369, "constant_log_loss": 1.0708964124424045, "market_log_loss": 0.9633033674838751, "beats_market_log_loss": false, "brier": 0.5718808928678263, "ece": 0.003057653995419029, "folds": {"2016": {"log_loss": 0.9311554698918992, "constant": 1.0486591740109976}, "2017": {"log_loss": 0.9466970558466395, "constant": 1.0653101817082464}, "2018": {"log_loss": 0.9629500115381435, "constant": 1.0698306763327297}, "2019": {"log_loss": 0.9758672520306151, "constant": 1.0700905866925532}, "2020": {"log_loss": 0.9817454390077527, "constant": 1.088584792121575}, "2021": {"log_loss": 0.9777655897456032, "constant": 1.0776110405436936}, "2022": {"log_loss": 0.9774189455468065, "constant": 1.0630571827898585}, "2023": {"log_loss": 0.9539785907577569, "constant": 1.0771866604812261}, "2024": {"log_loss": 0.9629244053984647, "constant": 1.0782152899318844}}, "betting": {"strategy": "blend_elo", "n_bets": 1107, "flagged_zero_stake": 1165, "total_staked": "2957.00", "pnl": "119.3400", "roi": 0.04035847142374028, "roi_90ci": [-0.004296610169491525, 0.08542469050894085], "roi_at_2pct_slippage": 0.01955130199526547, "final_bankroll": "219.3400", "max_drawdown": 0.45213311163246245, "avg_clv": 0.04055372427895408, "clv_beat_rate": 0.7368896925858951, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 8385, "flagged_zero_stake": 0, "total_staked": "12671.50", "pnl": "-98.2600", "roi": -0.007754409501637533, "roi_90ci": [-0.026530312648785904, 0.010544266191325015], "roi_at_2pct_slippage": -0.027599321311604783, "final_bankroll": "1.7400", "max_drawdown": 0.9948558758314856, "avg_clv": -0.012936776182852994, "clv_beat_rate": 0.4242604961832061, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 1106, "mean": 0.04055372427895408, "t": 16.775778343111902, "p_value": 9.626681464982347e-57, "alpha": 0.0025, "trials": 20}}');
INSERT INTO "model_gate_results" VALUES(16,'2026-11-07T03:57:48.183986+00:00','blend_dixon_coles',1,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": true, "clv_significant": true, "beats_naive_betting_roi": true}, "synthetic_data": false, "log_loss": 0.9633630044256636, "constant_log_loss": 1.0708964124424045, "market_log_loss": 0.9633033674838751, "beats_market_log_loss": false, "brier": 0.5718808308092518, "ece": 0.0030490236230480035, "folds": {"2016": {"log_loss": 0.9311665743305837, "constant": 1.0486591740109976}, "2017": {"log_loss": 0.9467488188539799, "constant": 1.0653101817082464}, "2018": {"log_loss": 0.9629502020025701, "constant": 1.0698306763327297}, "2019": {"log_loss": 0.9758671463552409, "constant": 1.0700905866925532}, "2020": {"log_loss": 0.9817458663805451, "constant": 1.088584792121575}, "2021": {"log_loss": 0.9777659400180958, "constant": 1.0776110405436936}, "2022": {"log_loss": 0.9773577174148359, "constant": 1.0630571827898585}, "2023": {"log_loss": 0.9539788475239298, "constant": 1.0771866604812261}, "2024": {"log_loss": 0.9629242078280418, "constant": 1.0782152899318844}}, "betting": {"strategy": "blend_dixon_coles", "n_bets": 1108, "flagged_zero_stake": 1170, "total_staked": "2944.50", "pnl": "118.6450", "roi": 0.04029376804211241, "roi_90ci": [-0.002855450236966825, 0.08664365832614324], "roi_at_2pct_slippage": 0.019487892681270165, "final_bankroll": "218.6450", "max_drawdown": 0.4528509022711159, "avg_clv": 0.04080790699297814, "clv_beat_rate": 0.7389340560072267, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 8385, "flagged_zero_stake": 0, "total_staked": "12671.50", "pnl": "-98.2600", "roi": -0.007754409501637533, "roi_90ci": [-0.026530312648785904, 0.010544266191325015], "roi_at_2pct_slippage": -0.027599321311604783, "final_bankroll": "1.7400", "max_drawdown": 0.9948558758314856, "avg_clv": -0.012936776182852994, "clv_beat_rate": 0.4242604961832061, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 1107, "mean": 0.04080790699297814, "t": 16.9140449094749, "p_value": 1.4806598912242642e-57, "alpha": 0.0025, "trials": 20}}');
INSERT INTO "model_gate_results" VALUES(17,'2026-11-07T03:57:48.183986+00:00','consensus_ev',1,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": true, "clv_significant": true, "beats_naive_betting_roi": true}, "synthetic_data": false, "log_loss": 0.9633033674838751, "constant_log_loss": 1.0708964124424045, "market_log_loss": 0.9633033674838751, "beats_market_log_loss": null, "brier": 0.5718447801683815, "ece": 0.004806612245394379, "folds": {"2016": {"log_loss": 0.9311635773308161, "constant": 1.0486591740109976}, "2017": {"log_loss": 0.9465621247963497, "constant": 1.0653101817082464}, "2018": {"log_loss": 0.9627826213054214, "constant": 1.0698306763327297}, "2019": {"log_loss": 0.9756271172459569, "constant": 1.0700905866925532}, "2020": {"log_loss": 0.981606050244437, "constant": 1.088584792121575}, "2021": {"log_loss": 0.9776814251885309, "constant": 1.0776110405436936}, "2022": {"log_loss": 0.9773433933731138, "constant": 1.0630571827898585}, "2023": {"log_loss": 0.9542083542349581, "constant": 1.0771866604812261}, "2024": {"log_loss": 0.9630005323983253, "constant": 1.0782152899318844}}, "betting": {"strategy": "consensus_ev", "n_bets": 813, "flagged_zero_stake": 1505, "total_staked": "1902.50", "pnl": "140.8600", "roi": 0.07403942181340342, "roi_90ci": [0.01205501190161333, 0.1393967194884626], "roi_at_2pct_slippage": 0.05255863337713535, "final_bankroll": "240.8600", "max_drawdown": 0.19386109425127893, "avg_clv": 0.05590472478908977, "clv_beat_rate": 0.7820197044334976, "ruined": false}, "baseline_betting": {"strategy": "favourite_flat", "n_bets": 8385, "flagged_zero_stake": 0, "total_staked": "12671.50", "pnl": "-98.2600", "roi": -0.007754409501637533, "roi_90ci": [-0.026530312648785904, 0.010544266191325015], "roi_at_2pct_slippage": -0.027599321311604783, "final_bankroll": "1.7400", "max_drawdown": 0.9948558758314856, "avg_clv": -0.012936776182852994, "clv_beat_rate": 0.4242604961832061, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 812, "mean": 0.05590472478908977, "t": 16.367439038856553, "p_value": 1.5219033941941507e-52, "alpha": 0.0025, "trials": 20}}');
INSERT INTO "model_gate_results" VALUES(18,'2026-11-07T03:57:48.183986+00:00','totals_poisson',0,'{"checks": {"beats_constant_log_loss": false, "beats_constant_majority_folds": false, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 0.7300799734470778, "constant_log_loss": 0.6915005931058816, "market_log_loss": 0.6701108700616808, "beats_market_log_loss": false, "brier": 0.2566961804042784, "ece": 0.07916038189032722, "folds": {"2019": {"log_loss": 0.7318005762329406, "constant": 0.6908375287741199}, "2020": {"log_loss": 0.7246899265253703, "constant": 0.6920698192973287}, "2021": {"log_loss": 0.7313198715357137, "constant": 0.6921639090129819}, "2022": {"log_loss": 0.748775289206177, "constant": 0.6922790533937176}, "2023": {"log_loss": 0.7283964183372931, "constant": 0.6901750676275007}, "2024": {"log_loss": 0.7149031147035474, "constant": 0.6913774922360669}}, "betting": {"strategy": "totals_poisson", "n_bets": 900, "flagged_zero_stake": 8681, "total_staked": "3030.50", "pnl": "-83.1500", "roi": -0.027437716548424352, "roi_90ci": [-0.0908226178700956, 0.031849424552429666], "roi_at_2pct_slippage": -0.046888962217455865, "final_bankroll": "16.8500", "max_drawdown": 0.8983837896514293, "avg_clv": -0.010923578275214563, "clv_beat_rate": 0.43777777777777777, "ruined": false}, "baseline_betting": {"strategy": "totals_favourite_flat", "n_bets": 10626, "flagged_zero_stake": 0, "total_staked": "15697.50", "pnl": "102.6750", "roi": 0.006540850453893932, "roi_90ci": [-0.00748957865708972, 0.021648863237779405], "roi_at_2pct_slippage": -0.013589966555183946, "final_bankroll": "202.6750", "max_drawdown": 0.4818738355070535, "avg_clv": -0.006126595134490375, "clv_beat_rate": 0.4616977225672878, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 900, "mean": -0.010923578275214563, "t": -4.486182196142965, "p_value": 0.999995904617448, "alpha": 0.0025, "trials": 20}}');
INSERT INTO "model_gate_results" VALUES(19,'2026-11-07T03:57:48.183986+00:00','totals_dixon_coles',0,'{"checks": {"beats_constant_log_loss": false, "beats_constant_majority_folds": false, "enough_bets": true, "positive_clv": false, "clv_significant": false, "beats_naive_betting_roi": false}, "synthetic_data": false, "log_loss": 0.6932987167369675, "constant_log_loss": 0.6915005931058816, "market_log_loss": 0.6701108700616808, "beats_market_log_loss": false, "brier": 0.2486260357447524, "ece": 0.051660615213389716, "folds": {"2019": {"log_loss": 0.6875044881280867, "constant": 0.6908375287741199}, "2020": {"log_loss": 0.6969924460601716, "constant": 0.6920698192973287}, "2021": {"log_loss": 0.7012505586781673, "constant": 0.6921639090129819}, "2022": {"log_loss": 0.697793396907493, "constant": 0.6922790533937176}, "2023": {"log_loss": 0.6823070132136345, "constant": 0.6901750676275007}, "2024": {"log_loss": 0.6931188073579801, "constant": 0.6913774922360669}}, "betting": {"strategy": "totals_dixon_coles", "n_bets": 2273, "flagged_zero_stake": 6867, "total_staked": "4995.00", "pnl": "-82.3100", "roi": -0.016478478478478477, "roi_90ci": [-0.05410708914067984, 0.02161714855433699], "roi_at_2pct_slippage": -0.03614890890890891, "final_bankroll": "17.6900", "max_drawdown": 0.8669924812030075, "avg_clv": -0.010467307884829921, "clv_beat_rate": 0.4373075230972283, "ruined": false}, "baseline_betting": {"strategy": "totals_favourite_flat", "n_bets": 10626, "flagged_zero_stake": 0, "total_staked": "15697.50", "pnl": "102.6750", "roi": 0.006540850453893932, "roi_90ci": [-0.00748957865708972, 0.021648863237779405], "roi_at_2pct_slippage": -0.013589966555183946, "final_bankroll": "202.6750", "max_drawdown": 0.4818738355070535, "avg_clv": -0.006126595134490375, "clv_beat_rate": 0.4616977225672878, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 2273, "mean": -0.010467307884829921, "t": -7.331802963960844, "p_value": 0.9999999999998429, "alpha": 0.0025, "trials": 20}}');
INSERT INTO "model_gate_results" VALUES(20,'2026-11-07T03:57:48.183986+00:00','totals_consensus_ev',1,'{"checks": {"beats_constant_log_loss": true, "beats_constant_majority_folds": true, "enough_bets": true, "positive_clv": true, "clv_significant": true, "beats_naive_betting_roi": true}, "synthetic_data": false, "log_loss": 0.6701108700616808, "constant_log_loss": 0.6915005931058816, "market_log_loss": 0.6701108700616808, "beats_market_log_loss": null, "brier": 0.23872753997367524, "ece": 0.0123264968982921, "folds": {"2019": {"log_loss": 0.6606640638483142, "constant": 0.6908375287741199}, "2020": {"log_loss": 0.6773010211757904, "constant": 0.6920698192973287}, "2021": {"log_loss": 0.6754018584469735, "constant": 0.6921639090129819}, "2022": {"log_loss": 0.6726773332944017, "constant": 0.6922790533937176}, "2023": {"log_loss": 0.6634488005213366, "constant": 0.6901750676275007}, "2024": {"log_loss": 0.6703802856283713, "constant": 0.6913774922360669}}, "betting": {"strategy": "totals_consensus_ev", "n_bets": 330, "flagged_zero_stake": 306, "total_staked": "468.00", "pnl": "89.6600", "roi": 0.19158119658119657, "roi_90ci": [0.06530825496342738, 0.31368033648790744], "roi_at_2pct_slippage": 0.16774957264957266, "final_bankroll": "189.6600", "max_drawdown": 0.09567474772850981, "avg_clv": 0.059340007301925124, "clv_beat_rate": 0.7909090909090909, "ruined": false}, "baseline_betting": {"strategy": "totals_favourite_flat", "n_bets": 10626, "flagged_zero_stake": 0, "total_staked": "15697.50", "pnl": "102.6750", "roi": 0.006540850453893932, "roi_90ci": [-0.00748957865708972, 0.021648863237779405], "roi_at_2pct_slippage": -0.013589966555183946, "final_bankroll": "202.6750", "max_drawdown": 0.4818738355070535, "avg_clv": -0.006126595134490375, "clv_beat_rate": 0.4616977225672878, "ruined": false}, "min_bets": 100, "clv_t_test": {"n": 330, "mean": 0.059340007301925124, "t": 11.640273709852494, "p_value": 9.259214221964524e-27, "alpha": 0.0025, "trials": 20}}');
CREATE TABLE paper_bets (
    bet_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    flagged_at       TEXT NOT NULL,
    kind             TEXT NOT NULL CHECK (kind IN ('arb', 'ev')),
    group_id         TEXT NOT NULL,
    event_id         TEXT NOT NULL REFERENCES events(event_id),
    bookmaker        TEXT NOT NULL,
    market           TEXT NOT NULL,
    outcome          TEXT NOT NULL,
    point            TEXT NOT NULL DEFAULT '',
    price            TEXT NOT NULL,
    stake            TEXT NOT NULL,
    fair_probability REAL NOT NULL,
    expected_value   REAL NOT NULL,
    probability_source TEXT NOT NULL,
    trusted          INTEGER NOT NULL CHECK (trusted IN (0, 1)),
    reason           TEXT NOT NULL
);
CREATE TABLE planned_runs (
    sport_key  TEXT NOT NULL,
    kind       TEXT NOT NULL,
    planned_at TEXT NOT NULL,
    ran_at     TEXT NOT NULL,
    PRIMARY KEY (sport_key, kind, planned_at)
);
CREATE TABLE quote_observations (
    quote_id   INTEGER NOT NULL REFERENCES quotes(quote_id),
    fetch_id   INTEGER NOT NULL REFERENCES api_fetches(fetch_id),
    fetched_at TEXT    NOT NULL,
    PRIMARY KEY (quote_id, fetch_id)
);
CREATE TABLE quotes (
    quote_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    fetch_id         INTEGER NOT NULL REFERENCES api_fetches(fetch_id),
    event_id         TEXT    NOT NULL REFERENCES events(event_id),
    bookmaker        TEXT    NOT NULL,
    market           TEXT    NOT NULL,
    outcome          TEXT    NOT NULL,
    point            TEXT    NOT NULL DEFAULT '',
    price            TEXT    NOT NULL,
    book_last_update TEXT    NOT NULL,
    fetched_at       TEXT    NOT NULL,
    -- price is in the key (schema v3): a book can change a price without
    -- bumping last_update, and that change must not be dropped as a dup.
    UNIQUE (event_id, bookmaker, market, outcome, point, book_last_update, price)
);
CREATE TABLE results (
    event_id   TEXT PRIMARY KEY REFERENCES events(event_id),
    home_score INTEGER NOT NULL,
    away_score INTEGER NOT NULL,
    recorded_at TEXT   NOT NULL
);
CREATE TABLE schema_version (
    version INTEGER NOT NULL
);
INSERT INTO "schema_version" VALUES(3);
CREATE INDEX ix_quotes_event_market
    ON quotes (event_id, market, point, fetched_at);
CREATE INDEX ix_quote_observations_time
    ON quote_observations (fetched_at);
CREATE TRIGGER trg_quotes_first_observation
    AFTER INSERT ON quotes BEGIN
    INSERT OR IGNORE INTO quote_observations (quote_id, fetch_id, fetched_at)
    VALUES (NEW.quote_id, NEW.fetch_id, NEW.fetched_at);
END;
CREATE INDEX ix_paper_bets_event ON paper_bets (event_id);
CREATE TRIGGER trg_paper_bets_no_update BEFORE UPDATE ON paper_bets BEGIN SELECT RAISE(ABORT, 'paper_bets is append-only'); END;
CREATE TRIGGER trg_paper_bets_no_delete BEFORE DELETE ON paper_bets BEGIN SELECT RAISE(ABORT, 'paper_bets is append-only'); END;
CREATE TRIGGER trg_bet_closing_lines_no_update BEFORE UPDATE ON bet_closing_lines BEGIN SELECT RAISE(ABORT, 'bet_closing_lines is append-only'); END;
CREATE TRIGGER trg_bet_closing_lines_no_delete BEFORE DELETE ON bet_closing_lines BEGIN SELECT RAISE(ABORT, 'bet_closing_lines is append-only'); END;
CREATE TRIGGER trg_bet_settlements_no_update BEFORE UPDATE ON bet_settlements BEGIN SELECT RAISE(ABORT, 'bet_settlements is append-only'); END;
CREATE TRIGGER trg_bet_settlements_no_delete BEFORE DELETE ON bet_settlements BEGIN SELECT RAISE(ABORT, 'bet_settlements is append-only'); END;
CREATE TRIGGER trg_model_gate_results_no_update BEFORE UPDATE ON model_gate_results BEGIN SELECT RAISE(ABORT, 'model_gate_results is append-only'); END;
CREATE TRIGGER trg_model_gate_results_no_delete BEFORE DELETE ON model_gate_results BEGIN SELECT RAISE(ABORT, 'model_gate_results is append-only'); END;
CREATE TRIGGER trg_backtest_trials_no_update BEFORE UPDATE ON backtest_trials BEGIN SELECT RAISE(ABORT, 'backtest_trials is append-only'); END;
CREATE TRIGGER trg_backtest_trials_no_delete BEFORE DELETE ON backtest_trials BEGIN SELECT RAISE(ABORT, 'backtest_trials is append-only'); END;
CREATE TRIGGER trg_bet_settlement_corrections_no_update BEFORE UPDATE ON bet_settlement_corrections BEGIN SELECT RAISE(ABORT, 'bet_settlement_corrections is append-only'); END;
CREATE TRIGGER trg_bet_settlement_corrections_no_delete BEFORE DELETE ON bet_settlement_corrections BEGIN SELECT RAISE(ABORT, 'bet_settlement_corrections is append-only'); END;
CREATE VIEW effective_settlements AS
SELECT s.bet_id,
       COALESCE(c.result, s.result) AS result,
       COALESCE(c.pnl, s.pnl)       AS pnl,
       s.settled_at                 AS settled_at,
       c.corrected_at               AS corrected_at,
       c.reason                     AS correction_reason,
       s.result                     AS original_result
FROM bet_settlements s
LEFT JOIN bet_settlement_corrections c
  ON c.correction_id = (SELECT MAX(correction_id) FROM bet_settlement_corrections x
                        WHERE x.bet_id = s.bet_id);
CREATE UNIQUE INDEX ux_paper_bets_flag ON paper_bets (kind, group_id, bookmaker, outcome);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('backtest_trials',40);
INSERT INTO "sqlite_sequence" VALUES('model_gate_results',20);
INSERT INTO "sqlite_sequence" VALUES('api_fetches',66);
COMMIT;

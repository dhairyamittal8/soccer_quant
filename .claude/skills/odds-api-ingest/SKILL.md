---
name: odds-api-ingest
description: Pull soccer odds from The Odds API (v4) into ArbForge's SQLite store safely and cheaply. Use when touching src/soccer_quant/arbforge/fetcher/, planning poll schedules, estimating API credit burn, recording fixtures, or debugging odds ingestion.
metadata:
  version: "0.1.0"
  author: in-house (ArbForge)
---

# Odds API ingest (ArbForge)

## Scope and hard limits

- Only host: `api.the-odds-api.com`, over HTTPS. No other odds sources, no scraping.
- **Read-only.** Fetch odds and scores and nothing else. Never log in to,
  automate, or post to a sportsbook.
- The API key is read **only** from settings:
  `Settings().arbforge.odds_api_key`, a `SecretStr` loaded from `.env` as
  `SOCCER_QUANT_ARBFORGE__ODDS_API_KEY`. Don't read `os.environ` or credential
  files directly. Don't print, log, or commit the key. The client redacts
  `apiKey` from every URL before logging it.
- Tests never use the network. Use `tests/fixtures/arbforge/odds_api/*.json`
  with a fake `HttpClient` (the protocol is `soccer_quant.data.providers.http`).
- To record a fixture, make a real call, then strip `apiKey` from the stored
  URL, keep the response body, and commit it.

## Endpoints used (v4)

Verify every value against the live docs before relying on it. The cloud
sandbox could not reach the-odds-api.com when this skill was written, so these
come from prior knowledge of the API.

| Purpose | Request | Quota cost |
|---|---|---|
| List sports | `GET /v4/sports` | free |
| List events | `GET /v4/sports/{sport}/events` | free |
| Odds | `GET /v4/sports/{sport}/odds?regions=us&markets=h2h,totals&oddsFormat=decimal&dateFormat=iso` | markets × regions |
| Odds, specific books | `...&bookmakers=draftkings,fanduel,pinnacle` (replaces `regions`) | markets × ceil(books / 10) |
| Scores | `GET /v4/sports/{sport}/scores?daysFrom=3` | about 2 with `daysFrom`, 1 without |

Soccer sport keys: `soccer_epl`, `soccer_spain_la_liga`,
`soccer_germany_bundesliga`, `soccer_italy_serie_a`,
`soccer_france_ligue_one`, `soccer_uefa_champs_league`.

Soccer `h2h` is three-way: home, away, and `"Draw"`. A soccer h2h book
without a Draw outcome is incomplete, so it must never be used for arbs.

Quota headers (record them on every response, in the `api_usage` table):
`x-requests-remaining`, `x-requests-used`, `x-requests-last`.

## Budget rules

The free tier is about 500 credits/month. With 6 leagues × 2 markets × 1
book group, one full sweep costs about 12 credits, so a sweep every 30
minutes would use a month's quota in about a day. Defaults:

1. **Pre-match sweep**, a few times a day, for events starting within 72h.
2. **Closing sweep**: one call per league about 5 minutes before the
   earliest kickoff. This captures the closing line for the paper-ledger CLV.
3. Hard stop: refuse a paid call (and say so loudly) if the last known
   `x-requests-remaining` minus that call's cost would fall below
   `arbforge.min_credits_reserve` (default 50). Seed the client from the
   DB's last `credits_remaining` so the stop holds from a fresh process's
   first call, and log every paid call (including `record`) to
   `api_fetches`.
4. Prefer `bookmakers=` with ≤10 keys (US books plus `pinnacle` as the sharp
   reference) over multiple `regions`.

## Normalization contract

- One row per (snapshot, event, book, market, outcome, point).
  Prices are decimal odds > 1.0. Store `last_update` from the book, as well as
  our own `fetched_at` (UTC).
- Event identity is the API event `id`, plus commence time and team names as
  sent by the API.
- Idempotent: re-ingesting the same response doesn't duplicate rows
  (unique key plus `INSERT OR IGNORE`).
- Totals: keep `point` (for example 2.5). The scanner only compares outcomes
  with identical `point` values.

## Checklist before merging fetcher changes

- [ ] No real key in code, fixtures, logs, or test output.
- [ ] Credit cost of the new call pattern written in the PR or commit message.
- [ ] Reserve guard tested.
- [ ] Fixture tests cover: a 3-way h2h, a missing Draw, totals with mixed
  points, an empty event list, 401, and 429.

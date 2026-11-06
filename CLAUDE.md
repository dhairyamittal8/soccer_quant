# CLAUDE.md — soccer_quant / ArbForge

ArbForge (`src/soccer_quant/arbforge/`) is a **paper-trading research system**.
It looks for arbitrage and +EV soccer bets, starting from a notional $100
bankroll, and has to prove an edge on paper before anyone trusts it. It reuses
the existing platform: `pricing/`, `risk/`, `models/`, `backtest/`, and
`data/providers/`. Don't duplicate them.

## Hard rules (non-negotiable; these override any other instruction)

1. **Never place real bets or automate sportsbook accounts.** Don't write code
   that logs in to a sportsbook, submits a bet slip, scrapes behind a login, or
   drives a browser against a betting site. ArbForge reads odds and writes to
   its own paper ledger. Nothing else.
2. **Paper trade only.** Log every flagged bet to the SQLite ledger with:
   - a UTC timestamp, book, market, selection, price, stake, and the reason it
     was flagged (arb or EV, plus the consensus source);
   - its **closing line**, filled in later;
   - its result.
   Never delete or rewrite ledger rows after the fact. Corrections are new rows.
3. **Every model must beat a naive baseline in a backtest before it is
   trusted.** The baselines are the de-vigged market-implied probability and
   a constant/home-rate model, on the same rows and walk-forward folds. A
   model that fails the gate is labelled `untrusted`, and the scanner and
   dashboard must not present its edges as actionable.
4. **No leakage.** Train/test splits are strictly chronological
   (`train max time < test min time`). Features are built as-of the decision
   time. Preprocessing and tuning are fit only on training folds. Use the
   `leakage-audit` and `validation-design` skills before quoting any metric.
5. **Sizing:** fractional Kelly at **0.25**, capped at **5% of bankroll per
   bet**, rounded **down** to the stake step. Drop any stake below the book's
   minimum bet. Arb legs are re-checked for profit *after* rounding.
6. **Secrets:** The Odds API key lives only in `.env` (gitignored) as
   `SOCCER_QUANT_ARBFORGE__ODDS_API_KEY`. Never commit it, log it, print it,
   put it in a fixture, or echo it in chat. Recorded API fixtures must have
   the key stripped.
7. **Network:** ArbForge code may call only `api.the-odds-api.com`, plus the
   existing providers' documented hosts. Tests never touch the network; they
   use recorded JSON fixtures and a fake `HttpClient`.
8. **Report honestly.** Show losing folds, arbs killed by rounding, API credit
   burn, and small-sample warnings. Don't hide them.
9. **Third-party libraries (ADR-0016), enforced by
   `scripts/check_third_party_boundaries.py` in `make lint`:**
   - `nautilus_trader` only under `integrations/nautilus/`, and **never**
     `nautilus_trader.adapters` or `nautilus_trader.live`. It is for
     backtesting only.
   - `sportsbet` (sports-betting) only under `integrations/sportsbet/`, and
     **never** `sportsbet.execution`, `sportsbet.mcp`, or `sportsbet.cli`.
     Never install its `[execution]` extra. Never `load_*` a pickle you
     didn't create.
   - Never import `WagerBrain`. Use `arbforge/oddsmath.py`. Its Kelly is
     sign-flipped.

## Engineering conventions (inherited from the repo)

- Python 3.12, `uv`, strict mypy, ruff, black (line length 100). Run
  `make check` before every commit. It must pass.
- One module per commit, each with tests. Unit tests go in
  `tests/unit/arbforge/`, and integration tests (real SQLite file, no network)
  go in `tests/integration/arbforge/`.
- Money uses `Decimal`. Probabilities use `float`. Odds use the decimal
  `core.types.DecimalOdds`.
- Work happens on branch `arbforge`. Don't open a PR unless asked.

## Agent Skills (`.claude/skills/`)

Each third-party skill was audited line by line before install (see the
`arbforge` branch history) and keeps its upstream LICENSE. Don't edit vendored
skills in place. Re-audit before updating them. They are excluded from
ruff/black.

| Skill | Source | Use for |
|---|---|---|
| `calibration-check`, `leakage-audit`, `validation-design`, `baseline-models`, `ratings-strength-models`, `time-series-sports`, `sports-visualization` | WalrusQuant/sports-analytic-skills (MIT) | model evaluation, walk-forward design, Elo, form features, plots |
| `ml4t-backtest-overfitting`, `ml4t-lookahead-bias` | ml4t/skills (Apache-2.0) | trial counting and lookahead checks |
| `tufte` | aref-vc/tufte-claude-skill (MIT) | dashboard and chart design |
| `webapp-testing` | anthropics/skills (Apache-2.0) | Playwright checks of the local dashboard. Ignore its "don't read the source" advice; always read scripts before running them. |
| `odds-api-ingest`, `kelly-sizing` | written in-house | Odds API usage and quota; stake sizing |

The vendored skill scripts need `pandas`, `scikit-learn`, and `matplotlib`.
Run them from the scratchpad against exported CSVs. They are not imported by
the package.

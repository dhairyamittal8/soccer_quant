#!/usr/bin/env bash
# One scheduled cloud run of the ArbForge paper loop. Paper only: nothing is
# ever placed. The container is fresh each run, so the ledger lives on the
# `arbforge-ledger` branch as SQL text (ledger.sql) plus the latest daily
# report: restore it, run one `fetcher tick` and the daily report, dump it
# back, commit and push.
#
# The Odds API key is never in this script, the repo or the environment: the
# cloud environment's network proxy injects it into the `x-api-key` header,
# so the process only needs a placeholder value.
set -euo pipefail

BRANCH=arbforge-ledger
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

export SOCCER_QUANT_ARBFORGE__ODDS_API_KEY="${SOCCER_QUANT_ARBFORGE__ODDS_API_KEY:-proxy-injected}"
# Runs are hourly, so a closing sweep must be due more than an hour before
# kickoff or a run can miss its window.
export SOCCER_QUANT_ARBFORGE__CLOSING_LEAD_MINUTES="${SOCCER_QUANT_ARBFORGE__CLOSING_LEAD_MINUTES:-65}"
export SOCCER_QUANT_ARBFORGE__DB_PATH="$ROOT/data/arbforge.sqlite3"

WT="$(mktemp -d)"
cleanup() { git worktree remove --force "$WT" >/dev/null 2>&1 || true; }
trap cleanup EXIT

git fetch -q origin "$BRANCH"
git worktree add -q --detach "$WT" "origin/$BRANCH"

if [ ! -f "$SOCCER_QUANT_ARBFORGE__DB_PATH" ]; then
  uv run python -m soccer_quant.arbforge restore --file "$WT/ledger.sql"
fi

status=0
uv run python -m soccer_quant.arbforge.fetcher tick || status=$?
# exit 2 = CLV drift alert (the report says so); not a failure of the run.
uv run python -m soccer_quant.arbforge report || true
uv run python -m soccer_quant.arbforge summary || true

uv run python -m soccer_quant.arbforge dump --file "$WT/ledger.sql"
mkdir -p "$WT/reports"
cp -f "$ROOT"/data/reports/*.md "$WT/reports/" 2>/dev/null || true

cd "$WT"
git add ledger.sql reports
if ! git diff --cached --quiet; then
  git commit -q -m "ledger: tick $(date -u +%Y-%m-%dT%H:%MZ)"
  git push -q origin "HEAD:$BRANCH"
fi
exit "$status"

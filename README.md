# soccer_quant

A quantitative research and pricing platform for soccer betting markets,
covering the Premier League, La Liga, Bundesliga, Serie A, Ligue 1, and the
UEFA club competitions (Champions League, Europa League, Conference
League).

This is a research-grade engineering platform, not a hobby betting script:
provider-agnostic data layer, fully typed Python, reproducible research,
and production-quality engineering throughout. See:

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — full system design and
  the rationale behind it, including a critical review of its own
  weaknesses.
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — the milestone-by-milestone
  implementation plan. Only one milestone is ever in progress at a time.
- [`docs/adr/`](docs/adr/README.md) — the decisions that shaped the system,
  the context that forced them, and the costs accepted.

## Status

Milestones 1 (project scaffolding), 2 (core domain types and canonical
schemas), and 3 (first real data provider — football-data.co.uk — plus
DuckDB+Parquet/PostgreSQL storage and the bronze→silver ingestion
pipeline for the Premier League) are complete. Milestone 4's feature
store infrastructure (point-in-time retrieval, snapshot/lineage
publishing, the feature definition registry, and a DuckDB+Parquet Gold
backend) is built and tested end-to-end, but its initial concrete
feature set (recent form, rest days, home/away splits) is not yet
implemented — see the roadmap. No models, pricing, or risk logic exists
yet by design.

Execution and backtesting will run on [NautilusTrader](https://nautilustrader.io),
consumed unmodified and confined behind a single integration package so the
rest of the platform stays engine-independent
([ADR-0002](docs/adr/0002-nautilus-integration-boundary.md)).

## Development setup

Requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/).

```bash
make install   # create the venv and install all dependencies (incl. dev)
make check     # lint, format-check, type-check, test — run before committing
```

See the `Makefile` for the full list of available targets, and
`.env.example` for the environment variables local development expects
(copy it to `.env` and fill in real values — `.env` is gitignored).

## Repository layout

See `docs/ARCHITECTURE.md` §4 for the full annotated layout and the
reasoning behind it.

# syntax=docker/dockerfile:1

# Multi-stage build: a shared `base` stage resolves and installs
# dependencies (the slow, cacheable part), then `dev` and `prod` diverge —
# `dev` gets the full dependency group (ruff/black/mypy/pytest) and the
# test suite for running checks in a container identical to CI; `prod` gets
# only runtime dependencies and none of the source outside `src/`, kept
# small and without tooling that has no business being in a shipped image.

ARG PYTHON_VERSION=3.12-slim

# --- base -------------------------------------------------------------
FROM python:${PYTHON_VERSION} AS base

# Installing uv by copying its published binary (rather than `pip install
# uv`) avoids bootstrapping pip solely to install the tool that replaces
# pip for this project's own dependency management.
COPY --from=ghcr.io/astral-sh/uv:0.12.1 /uv /uvx /bin/

WORKDIR /app

# Compiled bytecode at build time (not first-run) and hardlink-free copies
# — the default link mode assumes a shared uv cache across builds, which
# doesn't hold inside an isolated Docker build context.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:${PATH}"

# Dependency manifests copied — and installed — before the rest of the
# source tree, so that editing application code doesn't invalidate Docker's
# layer cache for the (much slower) dependency-resolution step.
COPY pyproject.toml uv.lock ./

# --- dev ----------------------------------------------------------------
FROM base AS dev

# --frozen: fail the build rather than silently re-resolving if uv.lock is
# out of sync with pyproject.toml — a container build is exactly the place
# where a silent, unreviewed dependency change should not happen.
RUN uv sync --frozen --dev --no-install-project

COPY . .
RUN uv sync --frozen --dev

# No CMD here: this stage is driven by docker-compose (tests, lint,
# type-check, an interactive shell) rather than run standalone, since
# Milestone 1 has no long-running application to serve yet.

# --- prod -----------------------------------------------------------------
FROM base AS prod

RUN uv sync --frozen --no-dev --no-install-project

# Only `src/` is copied — no tests/, docs/, or configs beyond what the app
# needs at runtime — so a prod image can't accidentally ship the test suite
# or leak repository-internal documentation.
COPY src/ src/
COPY pyproject.toml README.md ./
RUN uv sync --frozen --no-dev

# Running as root in a container is unnecessary privilege the process never
# needs, and a real ("known-uid") user rather than an arbitrary one keeps
# file ownership predictable for any mounted volume.
RUN groupadd --gid 1000 soccer_quant \
    && useradd --uid 1000 --gid soccer_quant --create-home soccer_quant
USER soccer_quant

# Smoke-test-style default command: Milestone 1 has no pipeline entry
# points yet (see docs/ROADMAP.md), so there is no real "run the app"
# command to default to honestly. This at least proves the image was built
# correctly and the package imports. Later milestones replace this with a
# real entry point (e.g. `soccer_quant.pipelines`) as one lands.
CMD ["python", "-c", "import soccer_quant; print(f'soccer_quant {soccer_quant.__version__} image OK')"]

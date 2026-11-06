.DEFAULT_GOAL := help
# Every recipe line runs in the same shell and stops on the first failing
# command — without this, `make`'s default per-line-subshell behavior would
# let e.g. a failed `cd` silently fall through to the next command.
.SHELLFLAGS := -eu -o pipefail -c
SHELL := bash

.PHONY: help install lint lint-fix format format-check typecheck test check \
        pre-commit-install pre-commit-run docker-build docker-up docker-down clean

help: ## Show this help.
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}'

install: ## Create the venv and install all dependencies (incl. dev).
	uv sync --dev --extra sportsbet
	uv run pre-commit install

lint: ## Lint (no fixes applied).
	uv run ruff check .
	uv run python scripts/check_third_party_boundaries.py

lint-fix: ## Lint and apply autofixes.
	uv run ruff check --fix .

format: ## Auto-format the codebase.
	uv run black .

format-check: ## Check formatting without modifying files (what CI runs).
	uv run black --check .

typecheck: ## Strict mypy type-check.
	uv run mypy src tests

test: ## Run the test suite with coverage.
	uv run pytest

check: lint format-check typecheck test ## Run everything CI runs, in the same order.

pre-commit-install: ## Install git hooks (also done by `make install`).
	uv run pre-commit install

pre-commit-run: ## Run all pre-commit hooks against the full tree.
	uv run pre-commit run --all-files

docker-build: ## Build both the dev and prod Docker images.
	docker build --target dev -t soccer_quant:dev .
	docker build --target prod -t soccer_quant:prod .

docker-up: ## Start the local dev stack (app + Postgres).
	docker compose up -d

docker-down: ## Stop the local dev stack.
	docker compose down

clean: ## Remove caches and build artifacts (not the venv or data/).
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov dist build
	find . -type d -name '__pycache__' -not -path './.venv/*' -exec rm -rf {} +

.DEFAULT_GOAL := help
.PHONY: help install api web sites check test test-e2e bench up down

help: ## Show this list
	@grep -E '^[a-z0-9-]+:.*##' $(MAKEFILE_LIST) | sed -E 's/:.*## /\t/' | expand -t 12

install: ## Install Python, Node and Chromium dependencies
	uv sync
	uv run playwright install chromium
	npm --prefix apps/web ci

api: ## Run the API on port 8000
	uv run operatorx-api

web: ## Run the dashboard on port 3000
	npm --prefix apps/web run dev

sites: ## Run the practice websites on port 8100
	uv run operatorx-sites

check: ## Lint and type-check everything
	uv run ruff check
	uv run ruff format --check
	uv run pyright
	npm --prefix apps/web run lint
	npm --prefix apps/web run typecheck

test: ## Run the Python and dashboard unit, integration and security tests
	uv run pytest -n 4 --dist worksteal --ignore tests/e2e
	npm --prefix apps/web test

test-e2e: ## Drive the real dashboard (needs a built dashboard running on port 3000)
	OPERATORX_TEST_WEB_URL=http://localhost:3000 uv run pytest tests/e2e

bench: ## Run the benchmark and write benchmarks/results
	uv run operatorx-bench

up: ## Build and start everything in Docker
	docker compose up --build --wait

down: ## Stop the Docker services and keep their data
	docker compose down

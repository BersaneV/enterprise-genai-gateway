.DEFAULT_GOAL := help
.PHONY: help install install-local doctor models up down migrate lint format typecheck arch test coverage coverage-strict infra check demo-ingest eval-local

UV ?= uv
CDK_VERSION := 2.1149.0
CHECKOV_VERSION := 3.4.14
COMPOSE := $(shell docker compose version >/dev/null 2>&1 && echo "docker compose" || echo docker-compose)
MODELS := qwen3.5:4b gpt-oss:20b qwen3-embedding:0.6b qwen3-vl:4b mxbai-embed-large:latest
export DATABASE_URL ?= postgresql://genai:local-dev-only@127.0.0.1:5432/genai

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

install: ## Install Python dependencies (app + infra)
	$(UV) sync --all-packages --locked

install-local: ## install + Docling (PDF, DOCX, audio parsing; pulls torch)
	$(UV) sync --all-packages --locked --extra docling

doctor: ## Check compose, Colima disk, Ollama and pinned model digests
	$(UV) run python tools/doctor.py

models: ## Pull the pinned Ollama models and verify their digests
	@for m in $(MODELS); do ollama pull $$m || exit 1; done
	$(UV) run python tools/doctor.py

up: ## Start local services (Postgres + pgvector, Phoenix)
	$(COMPOSE) up -d --wait

down: ## Stop local services
	$(COMPOSE) down

migrate: ## Apply database migrations (Alembic)
	$(UV) run alembic upgrade head

lint: ## Ruff lint and format check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format: ## Apply ruff fixes and formatting
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

typecheck: ## mypy --strict
	$(UV) run mypy

arch: ## Clean architecture contract (import-linter)
	$(UV) run lint-imports

test: ## Unit, architecture and infra tests
	$(UV) run pytest

coverage: ## Validate docs/coverage.md against the AIP-C01 guide
	$(UV) run python tools/coverage_check.py

coverage-strict: ## Final gate: fails while any skill is still planned
	$(UV) run python tools/coverage_check.py --strict

infra: ## cdk synth (cdk-nag fails on errors) + checkov
	cd infra && npx --yes aws-cdk@$(CDK_VERSION) synth --quiet
	$(UV) tool run checkov@$(CHECKOV_VERSION) -d infra/cdk.out --framework cloudformation --compact --quiet

check: lint typecheck arch test coverage infra ## Everything CI runs

demo-ingest: migrate ## Ingest data/corpus with Ollama (needs make up, models, install-local)
	$(UV) run python -m genai_platform.composition.ingestion ingest

eval-local: demo-ingest ## Golden retrieval eval with qwen3-embedding; report in evals/reports/
	$(UV) run python -m genai_platform.composition.ingestion eval evals/golden/slice-01.json

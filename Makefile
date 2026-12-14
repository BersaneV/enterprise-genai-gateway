.DEFAULT_GOAL := help
.PHONY: help install install-local doctor models up down migrate lint format typecheck arch test coverage coverage-strict infra check demo-ingest eval-local api web web-check eval-answers e2e openapi eval-security demo-security retention legacy-mock mcp-docs mcp-tools demo-agents bench demo-gateway

UV ?= uv
WEB := apps/web
CDK_VERSION := 2.1149.0
CHECKOV_VERSION := 3.4.14
COMPOSE := $(shell docker compose version >/dev/null 2>&1 && echo "docker compose" || echo docker-compose)
MODELS := qwen3.5:4b gpt-oss:20b qwen3-embedding:0.6b qwen3-vl:4b mxbai-embed-large:latest granite4:3b
# The development password of the reader role exists only when ENV is explicitly local.
export ENV ?= local
export DATABASE_URL ?= postgresql://genai:local-dev-only@127.0.0.1:5432/genai

help: ## List targets
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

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

$(WEB)/node_modules: $(WEB)/package-lock.json
	cd $(WEB) && npm ci
	@touch $@

web-check: $(WEB)/node_modules ## Front: oxlint, tsc and Vitest
	cd $(WEB) && npm run lint && npm run typecheck && npm test

check: lint typecheck arch test coverage infra web-check ## Everything CI runs

demo-ingest: migrate ## Ingest data/corpus with Ollama (needs make up, models, install-local)
	$(UV) run python -m genai_platform.composition.ingestion ingest

eval-local: demo-ingest ## Golden retrieval eval with qwen3-embedding; report in evals/reports/
	$(UV) run python -m genai_platform.composition.ingestion eval evals/golden/slice-01.json

api: migrate ## Run the API on :8000 (ENV=local: Ollama, pgvector, fastembed reranker)
	$(UV) run uvicorn --factory genai_platform.composition.api:create --port 8000

web: $(WEB)/node_modules ## Run the web app on :5173 (proxies /v1 to the API on :8000)
	cd $(WEB) && npx vite --port 5173

eval-answers: migrate ## Golden answers with the real model (needs demo-ingest); report in evals/reports/slice-02/
	$(UV) run python -m genai_platform.composition.api eval evals/golden/slice-02.json

e2e: migrate $(WEB)/node_modules ## Playwright journey on the local stack + Ollama; screenshots in evals/reports/slice-02/
	cd $(WEB) && npx playwright test

eval-security: migrate ## Development and held-out security datasets with the real model (needs demo-ingest); report in evals/reports/slice-03/
	$(UV) run python -m genai_platform.composition.governance eval evals/security/dataset.jsonl
	$(UV) run python -m genai_platform.composition.governance eval evals/security/heldout/dataset.jsonl

demo-security: migrate ## Slice 3 scenarios (PII, injections, lineage, SQL) through the API; evals/reports/slice-03/
	$(UV) run python -m genai_platform.composition.governance demo

retention: migrate ## Purge conversations and audit events older than policies/guardrails.yaml allows
	$(UV) run python -m genai_platform.composition.governance retention

openapi: ## Regenerate docs/openapi.json from the app
	UPDATE_OPENAPI=1 $(UV) run pytest -q --no-cov tests/test_rag_units.py -k openapi

legacy-mock: ## Slow, flaky legacy ticket system (mock) on :8200
	$(UV) run python -m genai_platform.composition.agents legacy-mock

mcp-docs: migrate ## docs-search MCP server (stateless streamable HTTP) on :8101; needs demo-ingest
	$(UV) run python -m genai_platform.composition.agents docs-search

mcp-tools: migrate ## enterprise-tools MCP server (compliance database, create_ticket) on :8102
	$(UV) run python -m genai_platform.composition.agents enterprise-tools

ATTEMPTS ?= 3
demo-agents: migrate ## Compliance review with the real model, approve and deny paths; evals/reports/slice-04/
	$(UV) run python -m genai_platform.composition.agents demo --attempts $(ATTEMPTS)

BENCH_ARGS ?=
bench: migrate ## Quality x cost x latency per catalog model with the real models; evals/reports/slice-05a/bench.md
	$(UV) run python -m genai_platform.composition.gateway bench evals/golden/slice-02.json $(BENCH_ARGS)

demo-gateway: migrate ## Routing, RBAC, fallback, limits, answer cache and batches through the API with the real models; evals/reports/slice-05b/
	$(UV) run python -m genai_platform.composition.gateway demo

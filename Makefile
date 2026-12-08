.DEFAULT_GOAL := help
.PHONY: help install up down lint format typecheck arch test coverage coverage-strict infra check

UV ?= uv
CDK_VERSION := 2.1149.0
CHECKOV_VERSION := 3.4.14

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

install: ## Install Python dependencies (app + infra)
	$(UV) sync --all-packages --locked

up: ## Start local services (Postgres + pgvector, Phoenix)
	docker compose up -d --wait

down: ## Stop local services
	docker compose down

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

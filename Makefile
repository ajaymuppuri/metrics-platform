# Metrics platform: one-command install and run.
#
#   make install   install everything (uv, Python packages, DuckDB extensions, ClickHouse)
#   make run       start everything (ClickHouse in the background, Dagster in the foreground)
#   make stop      stop the background services
#
# Skip ClickHouse with CLICKHOUSE=0, e.g. `make install CLICKHOUSE=0`.

SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
DATA := $(ROOT)/data
LOCAL_BIN := $(HOME)/.local/bin

UV := $(or $(shell command -v uv 2>/dev/null),$(LOCAL_BIN)/uv)
CLICKHOUSECTL := $(or $(shell command -v clickhousectl 2>/dev/null),$(LOCAL_BIN)/clickhousectl)

# ClickHouse is optional (see docs/adr/0007). 1 = install and run it, 0 = skip.
CLICKHOUSE ?= 1
CLICKHOUSE_VERSION ?= latest
CLICKHOUSE_DIR := $(DATA)/clickhouse

# Dagster keeps run history, schedules and sensor cursors here instead of a temp folder.
export DAGSTER_HOME := $(DATA)/dagster_home
DAGSTER_DEFS := packages/orchestration/definitions.py
DAGSTER_PORT ?= 3000

.PHONY: help install install-uv install-python install-duckdb install-clickhouse \
        run dagster clickhouse stop status ch-client test lint format readme

help: ## Show this help
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------

install: install-uv install-python install-duckdb ## Install everything
ifeq ($(CLICKHOUSE),1)
	@$(MAKE) --no-print-directory install-clickhouse
endif
	@echo ""
	@echo "Installed. Start everything with: make run"

install-uv: ## Install uv if it's missing
	@if [ -x "$(UV)" ]; then \
		echo "uv: $$($(UV) --version)"; \
	else \
		echo "Installing uv into $(LOCAL_BIN)..."; \
		curl -LsSf https://astral.sh/uv/install.sh | sh; \
	fi

install-python: ## Create .venv and install the locked Python packages
	$(UV) sync --frozen

install-duckdb: ## Download the DuckLake and SQLite extensions for DuckDB
	@mkdir -p $(DATA) $(DAGSTER_HOME)
	$(UV) run --frozen python -c "import duckdb; duckdb.sql('INSTALL ducklake; INSTALL sqlite;'); print('DuckDB', duckdb.__version__, 'extensions installed')"

# The ClickHouse server isn't available as a Python package, so uv can't install it;
# `clickhousectl local use` downloads it from builds.clickhouse.com. The management tool,
# clickhousectl, is on PyPI, but we install it with ClickHouse's official curl script
# instead, so the server and the tool that manages it come from the same place.
install-clickhouse: ## Install clickhousectl and the ClickHouse server
	@if [ ! -x "$(CLICKHOUSECTL)" ]; then \
		echo "Installing clickhousectl into $(LOCAL_BIN)..."; \
		curl -fsSL https://clickhouse.com/cli | sh; \
	fi
	$(CLICKHOUSECTL) local use $(CLICKHOUSE_VERSION)
	@mkdir -p $(CLICKHOUSE_DIR)
	@if [ ! -f $(CLICKHOUSE_DIR)/.initialised ]; then \
		cd $(CLICKHOUSE_DIR) && $(CLICKHOUSECTL) local init && touch .initialised; \
	fi

# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

run: ## Start everything; Ctrl-C stops it all
ifeq ($(CLICKHOUSE),1)
	@$(MAKE) --no-print-directory clickhouse
	@trap '$(MAKE) --no-print-directory stop' EXIT; \
	 CLICKHOUSE_ENABLED=1 $(MAKE) --no-print-directory dagster
else
	@$(MAKE) --no-print-directory dagster
endif

dagster: ## Start Dagster (UI on http://localhost:3000)
	@mkdir -p $(DAGSTER_HOME)
	@echo "Dagster UI: http://localhost:$(DAGSTER_PORT)  (Ctrl-C to stop)"
	$(UV) run --frozen dagster dev -f $(DAGSTER_DEFS) -p $(DAGSTER_PORT)

clickhouse: ## Start the ClickHouse server in the background
	@if [ ! -f $(CLICKHOUSE_DIR)/.initialised ]; then \
		echo "ClickHouse isn't installed. Run: make install-clickhouse"; exit 1; \
	fi
	@cd $(CLICKHOUSE_DIR) && $(CLICKHOUSECTL) local clickhouse start
	@echo "ClickHouse: http://localhost:8123"

stop: ## Stop background services (ClickHouse)
	@if [ -f $(CLICKHOUSE_DIR)/.initialised ]; then \
		cd $(CLICKHOUSE_DIR) && $(CLICKHOUSECTL) local clickhouse stop || true; \
	fi

status: ## Show what is running
	@if [ -f $(CLICKHOUSE_DIR)/.initialised ]; then \
		cd $(CLICKHOUSE_DIR) && $(CLICKHOUSECTL) local clickhouse list; \
	else echo "ClickHouse: not installed"; fi
	@if curl -fs -o /dev/null http://localhost:$(DAGSTER_PORT)/server_info; then \
		echo "Dagster: running on http://localhost:$(DAGSTER_PORT)"; \
	else echo "Dagster: not running"; fi

ch-client: ## Open a ClickHouse SQL shell
	@cd $(CLICKHOUSE_DIR) && $(CLICKHOUSECTL) local client

# ---------------------------------------------------------------------------
# Develop
# ---------------------------------------------------------------------------

test: lint ## Lint, check the README table, run tests
	$(UV) run --frozen python scripts/update_readme_packages.py --check
	@$(UV) run --frozen pytest -q || [ $$? -eq 5 ]   # 5 = no tests collected yet

lint: ## Check formatting and lint rules
	$(UV) run --frozen ruff check .
	$(UV) run --frozen ruff format --check .

format: ## Auto-format and fix lint issues
	$(UV) run --frozen ruff format .
	$(UV) run --frozen ruff check --fix .

readme: ## Regenerate the README package table from uv.lock
	$(UV) run --frozen python scripts/update_readme_packages.py

# Metrics platform: one-command install and run.
#
#   make install   install everything (uv, Python packages, DuckDB extensions, ClickHouse)
#   make run       start everything and print a ✓ / ✗ summary; Ctrl-C stops it all
#   make status    print the ✓ / ✗ summary for what's running
#   make stop      stop everything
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

# In a git worktree .git is a file, not a folder. `make worktree-setup` gives each worktree its
# own ports and ClickHouse database in data/worktree.mk; the main checkout uses the defaults.
WORKTREE := $(shell [ -f "$(ROOT)/.git" ] && echo 1)
-include $(DATA)/worktree.mk

# ClickHouse is optional (see docs/adr/0007). 1 = install and run it, 0 = skip.
# Off in worktrees: only the main checkout runs a server.
CLICKHOUSE ?= $(if $(WORKTREE),0,1)
CLICKHOUSE_VERSION ?= latest
CLICKHOUSE_DIR := $(DATA)/clickhouse

# Dagster keeps run history, schedules and sensor cursors here instead of a temp folder.
export DAGSTER_HOME := $(DATA)/dagster_home
DAGSTER_DEFS := packages/orchestration/definitions.py
DAGSTER_PORT ?= 3000
API_PORT ?= 8000
# How often Dagster's sensors check for changes, in seconds (e.g. make run SENSOR_INTERVAL=1).
SENSOR_INTERVAL ?= 5

# dbt and MetricFlow always run from the dbt project folder, against the lake in data/.
DBT_PROJECT := $(ROOT)/dbt
export METRICS_DATA_DIR := $(DATA)
export DBT_PROFILES_DIR := $(DBT_PROJECT)
ARGS ?=

# Passed to scripts/services.sh, which starts, stops and checks the services.
SERVICES := scripts/services.sh
export UV CLICKHOUSECTL CLICKHOUSE DAGSTER_DEFS DAGSTER_PORT API_PORT SENSOR_INTERVAL
# Keep everything local: opt clickhousectl out of telemetry (Dagster's is off in dagster.yaml).
export DO_NOT_TRACK := 1

.PHONY: help install install-uv install-python install-duckdb install-clickhouse dagster-config \
        run dagster clickhouse api mcp mcp-register mcp-config stop status logs ch-client ch-load dbt mf tables show sql \
        lake drop undrop landing lake-reset reset \
        test lint format readme

help: ## Show this help
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------

# Each step runs even if an earlier one failed, so the summary shows every ✓ / ✗.
INSTALL_STEPS := install-uv install-python install-duckdb dagster-config
ifeq ($(CLICKHOUSE),1)
INSTALL_STEPS += install-clickhouse
endif

install: ## Install everything, then print a ✓ / ✗ summary
	@for step in $(INSTALL_STEPS); do \
		$(MAKE) --no-print-directory $$step || echo "$$step failed; continuing"; \
	done
	@$(SERVICES) installed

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

dagster-config: ## Copy packages/orchestration/dagster.yaml to data/dagster_home (telemetry off, one lake writer)
	@mkdir -p $(DAGSTER_HOME)
	@cmp -s packages/orchestration/dagster.yaml $(DAGSTER_HOME)/dagster.yaml || { \
		cp packages/orchestration/dagster.yaml $(DAGSTER_HOME)/dagster.yaml; \
		echo "Updated $(DAGSTER_HOME)/dagster.yaml"; \
	}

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

# Without its own settings a worktree would use the main checkout's ports and ClickHouse tables.
define require_worktree_setup
	@if [ -n "$(WORKTREE)" ] && [ ! -f $(DATA)/worktree.mk ]; then \
		echo "This worktree has no ports of its own yet. Run: make worktree-setup"; \
		exit 1; \
	fi
endef

run: dagster-config ## Start ClickHouse, Dagster and the Metrics API; print a ✓ / ✗ summary; Ctrl-C stops it all
	$(require_worktree_setup)
	@$(SERVICES) run

dagster: dagster-config ## Start only Dagster, in the foreground with its logs (for debugging)
	$(require_worktree_setup)
	@mkdir -p $(DAGSTER_HOME)
	@echo "Dagster UI: http://localhost:$(DAGSTER_PORT)  (Ctrl-C to stop)"
	CLICKHOUSE_ENABLED=$(CLICKHOUSE) $(UV) run --frozen dagster dev -f $(DAGSTER_DEFS) -p $(DAGSTER_PORT)

clickhouse: ## Start the ClickHouse server in the background
	@if [ ! -f $(CLICKHOUSE_DIR)/.initialised ]; then \
		echo "ClickHouse isn't installed. Run: make install-clickhouse"; exit 1; \
	fi
	@cd $(CLICKHOUSE_DIR) && $(CLICKHOUSECTL) local clickhouse start
	@echo "ClickHouse: http://localhost:8123"

# The API reads dbt's semantic_manifest.json and manifest.json; parse once if they're missing.
api: ## Run only the Metrics API, in the foreground (API_PORT=...); make run starts it too
	$(require_worktree_setup)
	@[ -f $(DBT_PROJECT)/target/semantic_manifest.json ] || (cd $(DBT_PROJECT) && $(UV) run --frozen dbt parse)
	@echo "Metrics API: http://localhost:$(API_PORT)  (docs: /docs, Ctrl-C to stop)"
	$(UV) run --frozen uvicorn --app-dir packages metrics_api.app:app --port $(API_PORT)

# The MCP server speaks the MCP protocol on stdout, so these targets print nothing else there.
MCP_NAME := metrics-platform
MCP_COMMAND := $(ROOT)/.venv/bin/python
MCP_SERVER := $(ROOT)/packages/mcp_server/server.py

mcp: ## Run the MCP server on stdio (Claude normally starts it; see docs/claude-setup.md)
	@[ -f $(DBT_PROJECT)/target/semantic_manifest.json ] || (cd $(DBT_PROJECT) && $(UV) run --frozen dbt parse) >&2
	@$(MCP_COMMAND) $(MCP_SERVER)

mcp-register: ## Register the MCP server with Claude Code for this repo (local scope)
	@command -v claude >/dev/null || { echo "Claude Code (the claude command) isn't installed."; exit 1; }
	@[ -f $(DBT_PROJECT)/target/semantic_manifest.json ] || (cd $(DBT_PROJECT) && $(UV) run --frozen dbt parse)
	claude mcp add --scope local $(MCP_NAME) -- $(MCP_COMMAND) $(MCP_SERVER)

mcp-config: ## Print the entry to add to the Claude desktop app's claude_desktop_config.json
	@printf '{\n  "mcpServers": {\n    "%s": {\n      "command": "%s",\n      "args": ["%s"]\n    }\n  }\n}\n' \
		"$(MCP_NAME)" "$(MCP_COMMAND)" "$(MCP_SERVER)"

stop: ## Stop everything started by make run
	@$(SERVICES) stop

status: ## Print the ✓ / ✗ summary for what's running
	@$(SERVICES) status

logs: ## Follow the service logs
	@mkdir -p $(DATA)/logs && touch $(DATA)/logs/{dagster,clickhouse,api}.log
	tail -n 20 -f $(DATA)/logs/dagster.log $(DATA)/logs/clickhouse.log $(DATA)/logs/api.log

ch-client: ## Open a ClickHouse SQL shell
	@cd $(CLICKHOUSE_DIR) && $(CLICKHOUSECTL) local client

# Dagster keeps ClickHouse up to date day by day; this copies every day at once (first load, repair).
ch-load: ## Copy every day of the core_metrics tables into ClickHouse (ClickHouse must be running)
	$(require_worktree_setup)
	@$(UV) run --frozen python packages/orchestration/clickhouse_sink.py load-all $(if $(TABLE),--table $(TABLE))

# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

dbt: ## Run dbt against the lake, e.g. make dbt ARGS="build" (default: build)
	@mkdir -p $(DATA)
	cd $(DBT_PROJECT) && $(UV) run --frozen dbt $(or $(ARGS),build)

mf: ## Run MetricFlow, e.g. make mf ARGS="query --metrics spike_revenue --group-by metric_time__day"
	cd $(DBT_PROJECT) && $(UV) run --frozen mf $(or $(ARGS),list metrics)

# Query the lake with plain SQL (read-only). Tables are layer.table, e.g. base.spike_events.
# LIMIT caps the rows printed (default: 20 for show, 100 for sql).
LIMIT ?=

tables: ## List every table in each layer, with row counts
	@$(UV) run --frozen python scripts/lake.py tables

show: ## Preview a table, e.g. make show T=base.spike_events [LIMIT=50]
	@$(UV) run --frozen python scripts/lake.py show "$(T)" $(if $(LIMIT),--limit $(LIMIT))

sql: ## Run SQL against the lake, e.g. make sql Q="select * from core_metrics.spike_daily_revenue"
	@$(UV) run --frozen python scripts/lake.py sql "$(Q)" $(if $(LIMIT),--limit $(LIMIT))

# Refuse to delete files that a running Dagster or ClickHouse may be using.
define require_stopped
	@if $(SERVICES) running; then \
		echo "Services are running. Stop them first (Ctrl-C in the make run terminal, or make stop)."; \
		exit 1; \
	fi
endef

# Synthetic source data: batches of files in data/landing/ (packages/generator/landing.py).
GENERATOR := packages/generator/landing.py

lake: ## Build the lake: starting history into data/landing (if empty), load raw, build every layer
	$(require_stopped)
	@mkdir -p $(DATA)
	@$(UV) run --frozen python $(GENERATOR) init
	@$(UV) run --frozen python packages/orchestration/raw_loader.py load-all
	cd $(DBT_PROJECT) && $(UV) run --frozen dbt build --full-refresh

drop: ## Drop the next batch into data/landing (DATE=YYYY-MM-DD, DAYS=n, LATE=n)
	@$(UV) run --frozen python $(GENERATOR) drop $(if $(DATE),--date $(DATE)) $(if $(DAYS),--days $(DAYS)) $(if $(LATE),--late $(LATE))

undrop: ## Delete the last batch from data/landing
	@$(UV) run --frozen python $(GENERATOR) undrop

landing: ## List the files in data/landing by day
	@$(UV) run --frozen python $(GENERATOR) status

lake-reset: ## Delete the lake: landing files, DuckLake tables and catalog
	$(require_stopped)
	rm -rf $(DATA)/landing $(DATA)/lake $(DATA)/catalog.sqlite $(DATA)/catalog.sqlite-*
	@echo "Lake deleted. Tools stay installed."

reset: lake-reset ## Back to just-installed: also clears Dagster history, logs and dbt build files
	rm -rf $(DAGSTER_HOME) $(DATA)/logs $(DBT_PROJECT)/target $(DBT_PROJECT)/logs
	@$(MAKE) --no-print-directory dagster-config
	@echo "Reset done. Tools stay installed."

# ---------------------------------------------------------------------------
# Worktrees: one per change, so several people or agents can work at once
# ---------------------------------------------------------------------------

.PHONY: worktree worktree-setup worktrees worktree-remove
WORKTREES := scripts/worktree.sh

worktree: ## New worktree and branch from the latest main, ready to use: make worktree NAME=build/foo
	@$(WORKTREES) new "$(NAME)"

worktree-setup: ## Set up the worktree you're in: its own ports, .venv and data/
	@$(WORKTREES) setup

worktrees: ## List worktrees with their branches and ports
	@$(WORKTREES) list

worktree-remove: ## Stop a worktree's services and delete it, keeping the branch: NAME=build/foo
	@$(WORKTREES) remove "$(NAME)"

# ---------------------------------------------------------------------------
# Develop
# ---------------------------------------------------------------------------

test: lint ## Lint, check the README table, run tests (including the dbt + DuckLake + MetricFlow checks)
	$(UV) run --frozen python scripts/update_readme_packages.py --check
	$(UV) run --frozen pytest -q

lint: ## Check formatting and lint rules
	$(UV) run --frozen ruff check .
	$(UV) run --frozen ruff format --check .

format: ## Auto-format and fix lint issues
	$(UV) run --frozen ruff format .
	$(UV) run --frozen ruff check --fix .

readme: ## Regenerate the README package table from uv.lock
	$(UV) run --frozen python scripts/update_readme_packages.py

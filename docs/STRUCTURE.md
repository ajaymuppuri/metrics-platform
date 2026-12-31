# Repository structure

Where everything lives, and where new things go. Read this before making changes; update it when you add, move or remove a folder. Rules for working here: [`AGENTS.md`](../AGENTS.md).

## Map

```
metrics-platform/
├── AGENTS.md                 Rules for agents and people working in the repo
├── CLAUDE.md                 Points Claude Code at AGENTS.md
├── README.md                 Quick start, install, run, query the lake, commands
├── Makefile                  Every command (make install / run / dbt / test / …); `make` lists them
├── pyproject.toml            Python dependencies, ruff config, README package-table descriptions
├── uv.lock                   Exact locked versions (never edit by hand: `uv lock`)
├── .python-version           Python 3.12
├── .pre-commit-config.yaml   Git hook: `make lint` before every commit (installed by `make install` / `make hooks`)
│
├── dbt/                      dbt project: the lake's layers (dbt/README.md: project settings)
│   ├── dbt_project.yml       Project settings: folder → schema, lake_start_date, telemetry off
│   ├── profiles.yml          Connection: in-memory DuckDB + DuckLake lake attached as `lake`
│   ├── macros/               generate_schema_name, generate_alias_name (naming rules); net_revenue_matches_raw (a data test: net revenue calculated again from raw, ADR-0012); record_test_results (keeps every data test's result in checks.test_results, ADR-0013)
│   └── models/               One folder per layer, each with a README
│       ├── _teams.yml        The teams that own metrics and models, as dbt groups; the only list (ADR-0010)
│       ├── raw/              `raw`: dbt source declarations (_raw_sources.yml); loaded by the raw loader
│       ├── base/             `base`: typed, cleaned, deduplicated; reads raw
│       ├── core_metrics/     `core_metrics`: rollups + MetricFlow semantic models and metrics; reads base
│       └── presentation/     `presentation`: report-ready tables; reads core_metrics
│
├── packages/                 Python code, one folder per component
│   ├── generator/
│   │   ├── landing.py        Synthetic source: make lake / generate / drop / undrop / landing, `fixture`, and `sample` (the sample experiment into the app's folders); a day without rows gets a header-only batch
│   │   └── saas.py           The SaaS simulation (reference data, FX rates, accounts, subscriptions, invoice lines, purchases, payments, refunds, credits, chargebacks, page views and clicks, releases); no file writing
│   ├── metrics_api/          Metrics API (make api)
│   │   ├── service.py        MetricFlow adapter: definitions, lineage, compile, read-only run, experiment results and their statistics (MCP uses it too)
│   │   ├── teams.py          `Team` enum, built from dbt/models/_teams.yml when imported
│   │   └── app.py            FastAPI endpoints over service.py, including /experiments
│   ├── mcp_server/
│   │   └── server.py         MCP server for Claude (stdio): five read-only tools over metrics_api/service.py
│   └── orchestration/        Dagster
│       ├── definitions.py    one raw asset per raw table + dbt models as assets (layer/table), daily partitions, landing sensor, automation, lake_writer pool; ClickHouse copies when CLICKHOUSE_ENABLED=1
│       ├── raw_loader.py     RAW_TABLES registry; loads days (or a whole table) of landing files into raw (Dagster assets and make lake)
│       ├── clickhouse_sink.py  Copies and checks a day of a core_metrics table in ClickHouse (Dagster asset and make ch-load)
│       ├── clickhouse/core_metrics/  ClickHouse DDL, one .sql per copied table (table + staging table)
│       └── dagster.yaml      Instance settings, copied to data/dagster_home/ (telemetry off, one writer per pool)
│
├── scripts/                  Helper scripts called by the Makefile
│   ├── services.sh           Start / stop / health-check services; the ✓ / ✗ summaries
│   ├── fresh.py              `make run` FRESH=1: wipe the derived data, drop the ClickHouse database, record the build in Dagster's history (`record-build`), print the Data line
│   ├── lake.py               Read-only SQL on the lake (make tables / show / sql)
│   ├── sort_dbt_yaml.py      Sorts the dbt YAML under dbt/models/ by name (make format; make lint runs --check)
│   └── update_readme_packages.py   Regenerates the README package table from uv.lock
│
├── tests/                    pytest suite (make test)
│   ├── lakes.py              Helpers the test files share: land the revenue and experiment fixtures, run dbt and mf on a lake, connect, the hand-worked daily NR
│   ├── test_dbt_ducklake.py  dbt + DuckLake + MetricFlow on the starting-history lake: partitions, every layer's tables, values, MetricFlow, make tables / sql
│   ├── test_dbt_rebuilds.py  dbt writing to a built lake: rebuilding one day leaves the others alone; another process reads while dbt writes
│   ├── test_small_lake.py    make lake ACCOUNTS=1 over 8 days: a small generated history with no chargebacks builds every layer
│   ├── test_orchestration.py Dagster: asset graph mirrors the layers; one day vs a range
│   ├── test_landing.py       Raw loader and the revenue fixture command
│   ├── test_raw_loading.py   Raw loading of every table on the revenue fixture: rows per day, whole tables, a second batch
│   ├── test_base_models.py   base models on the revenue fixture: rows after dedupe, normalised values, types, chargeback keys
│   ├── test_base_experiments.py  base.exposures and base.conversions on the experiment fixture: dedupe on event_id, UTC timestamps, a one-day rerun, an event in the wrong day's folder
│   ├── test_core_metrics.py  core_metrics revenue tables on the revenue fixture: event rows, NR by unit and country, rollup, reconciliation, missing FX rate
│   ├── test_core_metrics_late.py  core_metrics on changed revenue data, each test on its own lake: late refund and late lost chargeback, a payment refunded and lost in a chargeback
│   ├── test_net_revenue_matches_raw.py  The second calculation of net revenue: fails on a wrong amount, country, plan or flag, on its own day only
│   ├── test_record_test_results.py  checks.test_results: a row per data test and build, the days checked, failed and skipped tests
│   ├── test_experiments.py   core_metrics.experiment_visitors and the four experiment metrics on the experiment fixture: variant, exclusion, the 168-hour window, MetricFlow by variant and day, a rerun
│   ├── test_sample_experiment.py  make lake EXPERIMENTS=sample: delivery into an empty and a generated landing folder, a rerun, the refusals, an unknown value, and the results after a build
│   ├── test_experiment_results.py  GET /experiments, /experiments/{key}/results and the MCP tool get_experiment_results on the experiment fixture: whole range, a date range, no_visitors, 404, 422, a key with SQL in it; the statistics' null cases
│   ├── test_product.py       core_metrics.product_events and product_changes and the two product metrics on the revenue fixture
│   ├── test_subscriptions.py core_metrics.subscription_days and ARR on the revenue fixture, also after a plan change and a cancellation
│   ├── test_presentation_revenue.py  presentation.daily_revenue on the revenue fixture: NR per org, one row per day and org, components match core_metrics
│   ├── test_generator.py     SaaS generator: determinism, integrity, FX, cross-border share, money consistency, late refunds and credits, chargeback lifecycle, drop equals a full generation
│   ├── test_fresh.py         The wipe step of make run (exact paths, dagster.yaml stays); record-build (a late day reaches core_metrics only with it); the Data line without data; the generator's default start; a dropped day with no sparse-table rows still reaches core_metrics
│   ├── test_landing_sensor.py Landing sensor, evaluated directly
│   ├── test_sort_dbt_yaml.py The dbt YAML sort: every named list by name, sections in order, comments move with their item, --check
│   ├── test_teams.py         Teams: Python reads the dbt groups; the owner of every metric and of every core_metrics and presentation model
│   ├── test_auto_refresh.py  Automation conditions, evaluated directly (daily days, whole tables)
│   ├── test_metrics_api.py   Metrics API: every endpoint on the revenue fixture lake, golden values, sandbox
│   ├── test_mcp_server.py    MCP tools through the MCP SDK client, in-process and over stdio
│   ├── test_clickhouse_replace_partition.py   The ClickHouse mechanics the sink relies on: Arrow insert, REPLACE PARTITION, DROP PARTITION on an empty day
│   ├── test_clickhouse_sink.py   The sink against ClickHouse: copy, one day only, empty days, check, the Dagster asset, the revenue tables and every query in docs/clickhouse-analysis.md
│   ├── fixtures/revenue/     Hand-written landing fixture for the revenue tables (3 days, 2 batches); `landing.py fixture` copies it; README has the layout
│   ├── fixtures/experiments/ Hand-written landing fixture for the app's exposures and conversions (9 days, a re-sent exposure, a duplicate trial); tests and `landing.py sample` use it; README has the counts
│   └── conftest.py           Shared fixtures: ClickHouse client and a throwaway database per test; the read-only starting-history lake; one `dbt parse` before the workers start
│
├── docs/
│   ├── DESIGN.md             Architecture, layers, naming, stack, risks
│   ├── ROADMAP.md            Planned PRs, in order, with acceptance criteria
│   ├── STRUCTURE.md          This file
│   ├── clickhouse-analysis.md  Example ClickHouse SQL on revenue_events and daily_revenue (every query is run by a test)
│   ├── claude-setup.md       Registering the MCP server with Claude Code and the Claude desktop app
│   └── adr/                  Decision records, numbered (0001-…); add a new one per decision
│
└── .github/workflows/
    ├── ci.yml                make install CLICKHOUSE=0, make lint (its own step), make test on every PR, with a ClickHouse service container
    ├── readme-packages.yml   Regenerates the README package table when dependencies change
    ├── harness-review.yml    Sets the harness/review status from the harness reviewer's verdict (copied from agents-harness, and also accepts the bot's reviews)
    └── bot-review.yml        Posts an agent's review, or its reply to a review comment, as ajay-reviewer-bot (ADR-0011)
```

## Generated and local-only (git-ignored, never edit or commit)

| Path | What it is | Created by |
|---|---|---|
| `.venv/` | Python environment | `make install` |
| `data/landing/` | Source files: `<table>/event_date=<day>/batch-NNNN.csv`. The generator owns the revenue tables; the exp-assignments app owns `exposures` and `conversions` (ADR-0009; `make lake EXPERIMENTS=sample` adds the sample there) | `make lake`, `make generate`, `make drop`, `make undrop`; the exp-assignments app |
| `data/lake/`, `data/catalog.sqlite` | The DuckLake lake: Parquet files and catalog | `make dbt`, Dagster |
| `data/dagster_home/` | Dagster run history, schedules, sensor state (wiped by `make run` unless `FRESH=0`; `dagster.yaml` stays) | `make run` |
| `data/clickhouse/` | Local ClickHouse server config and data | `make install`, `make run` |
| `data/logs/` | Service logs | `make run` |
| `dbt/target/`, `dbt/logs/` | dbt build output and logs | dbt |

`make run` (unless `FRESH=0`) and `make lake-reset` delete the lake and every landing folder, including the app's `exposures` and `conversions`; `make reset` also clears Dagster history, logs and dbt output.

## Where does a new … go?

| New thing | Where | Also |
|---|---|---|
| Raw input table | One line in `RAW_TABLES` in `packages/orchestration/raw_loader.py` (the Dagster asset and sensor follow); declared in `dbt/models/raw/_raw_sources.yml` | `event_time: event_date` on the source |
| Cleaned version of a raw table | `dbt/models/base/base_<table>.sql` + YAML with tests | Microbatch config if it's an event table |
| Business rule, join or daily rollup | `dbt/models/core_metrics/core_metrics_<table>.sql` | Reconciliation test against base |
| Metric or semantic model | YAML next to its table in `dbt/models/core_metrics/` | Dimensions must exist in the table; `make mf ARGS="validate-configs"` |
| ClickHouse copy of a new daily `core_metrics` table | Nothing in Dagster: the asset follows the dbt model. Add `packages/orchestration/clickhouse/core_metrics/<table>.sql` | Column types match the dbt model; `tests/test_orchestration.py` fails without the file |
| Report table | `dbt/models/presentation/presentation_<table>.sql` | No new logic |
| Team that owns metrics or models | `dbt/models/_teams.yml`, the only list | Python and metrics-copilot read it. If it takes over a metric or model, change the owner there and in `tests/test_teams.py` |
| dbt macro | `dbt/macros/` | `dbt/README.md` macros table |
| Python component (generator, API, MCP server) | `packages/<name>/` | See ROADMAP for which PR adds it |
| Dagster asset, sensor or schedule | `packages/orchestration/definitions.py` | Lake-writing assets use `pool="lake_writer"`. dbt models become assets automatically: don't define them by hand |
| Dagster instance setting | `packages/orchestration/dagster.yaml` | Never edit `data/dagster_home/dagster.yaml`: it's overwritten |
| Make command | `Makefile`, with a `## help` comment | README "Other commands" |
| Helper script for a Make target | `scripts/` | |
| Python dependency | `pyproject.toml` → `uv lock` → `make readme` | `[tool.readme-packages.purpose]` entry |
| Test | `tests/test_<area>.py` | Hand-checked expected values |
| Claude Code skill or agent for planning and building epics | The [agents-harness](https://github.com/ajaymuppuri/agents-harness) repo, not here | Rules specific to this repo go in `AGENTS.md` |
| Architectural decision | `docs/adr/NNNN-<title>.md` | Link it from DESIGN.md §15 |

## Planned (not created yet)

Don't create these early or somewhere else; they belong to the roadmap PR shown.

| Path | Roadmap PR |
|---|---|
| Raw assets and landing sensor for every declared source table (in `packages/orchestration/`) | Epic #25 (#30): generic raw tables |
| `core_metrics.revenue_events`, `core_metrics.daily_revenue`, `presentation.daily_revenue` | Epic #25 (#32–#33): core metrics and presentation |

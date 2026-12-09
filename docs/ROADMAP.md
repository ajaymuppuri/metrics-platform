# Roadmap

Implementation is split into nine PRs, each independently reviewable and green in CI. Trigger them in order; each lists its scope and acceptance criteria. See [DESIGN.md](DESIGN.md) for the architecture.

---

## PR 1 — Scaffold and compatibility spike

**Scope**
- uv workspace (Python 3.12), packages `generator`, `orchestration`, `metrics_api`, `mcp_server`; `transform/` dbt project skeleton.
- Resolve and pin: dagster 1.13.x, dagster-dbt 0.29.x, dbt-core 1.12.x, dbt-duckdb, dbt-metricflow ≥ 0.212, one DuckDB version compatible with all of them.
- `profiles.yml` attaching DuckLake with a SQLite catalog.
- Spike: one toy model + one semantic model + one metric; `dbt build` writes a partitioned DuckLake table; `mf query --explain` compiles and runs against it; a second process reads concurrently.
- Makefile (`setup`, `test`), ruff config, `.gitignore` for `data/`, CI skeleton.

**Acceptance**
- `make setup && make test` passes on a clean clone with no network calls after install.
- Spike proves dbt-duckdb + MetricFlow + DuckLake (SQLite catalog) work together; pinned versions recorded in DESIGN.md §12.
- If the spike fails, stop and revise ADR-0002/0003 before PR 2.

## PR 2 — Synthetic data generator

**Scope**
- Seeded generator for accounts, plans, subscriptions, invoice lines (with discounts), refunds and credits.
- Parameters `--days` (30), `--accounts` (1000), `--seed`, `--as-of`; writes Hive-partitioned Parquet to `data/landing/<table>/event_date=…/`.
- `land` mode: one new day plus late refunds/credits written into past partitions.

**Acceptance**
- Same seed → byte-identical output.
- Unit tests for referential integrity and late-data share.

## PR 3 — Raw ingestion and dbt base layer

**Scope**
- Ingestion logic that loads one landing partition into DuckLake `raw.*` (delete+insert per event_date).
- dbt `base_*` models, partitioned by event_date, implementing the `min_date`/`max_date` partition contract.
- Generic tests (unique, not_null, relationships, accepted_values).

**Acceptance**
- `dbt build` over a seeded 5-day dataset passes; rebuilding one date leaves other dates untouched.

## PR 4 — Aggregated layer, semantic layer and presentation

**Scope**
- `agg_daily_revenue` (event_date × plan_tier × billing_interval × country), `metricflow_time_spine`.
- Semantic model and metrics: `gross_billed_revenue`, `discounts`, `credits`, `refunds`, `net_revenue` (derived) with governance `meta`.
- `rpt_daily_revenue` presentation model.
- Reconciliation test (agg vs base); golden queries comparing MetricFlow output to hand-written SQL.

**Acceptance**
- `mf validate-configs` passes; golden queries match exactly on the seeded dataset.

## PR 5 — Dagster orchestration

**Scope**
- Shared `DailyPartitionsDefinition`; landing asset on a daily cron (Europe/Berlin).
- Late-data sensor over the landing zone with a cursor.
- Raw ingestion assets; `@dbt_assets` with partition vars; unpartitioned dimension assets.
- `AutomationCondition.eager()` on dbt assets; dbt tests as asset checks; writer concurrency limit 1.
- `make backfill`, `make dev`, `make land`.

**Acceptance**
- Landing late refunds for date D re-materializes D (and only D) through raw → base → agg → presentation.
- Definitions load test in pytest; lineage visible in the Dagster UI.

## PR 6 — Metrics API

**Scope**
- FastAPI: `/health`, `/metrics`, `/metrics/{name}` (with lineage), `/dimensions`, `/query/compile`, `/query/run`.
- MetricFlow engine adapter module; read-only DuckLake attachment; row limit and timeout; structured errors.

**Acceptance**
- Contract tests for every endpoint on a tiny seeded lake.
- `/query/run` for `net_revenue` by day matches the golden query.

## PR 7 — MCP server and Claude setup

**Scope**
- MCP server (stdio): `list_metrics` (name + synonym search), `describe_metric`, `compile_metric_query`, `run_metric_query`.
- `docs/claude-setup.md` for the Claude desktop app and Claude Code; `make mcp`.

**Acceptance**
- Tool tests with the MCP SDK test client.
- "NR" resolves to `net_revenue`; unknown metrics return a structured "no matching metric".

## PR 8 — End-to-end CI and demo

**Scope**
- CI runs the full pipeline on a tiny dataset: ruff, generator, dbt build, MetricFlow validation, golden queries, pytest.
- `make demo`: backfill, then answer "what is my daily NR revenue?" through the API.
- README with quick start and architecture diagram.

**Acceptance**
- A fresh clone reaches a working demo with `make setup && make demo`.
- CI green on the PR.

## PR 9 — ClickHouse analysis sink (optional)

Can start any time after PR 5. See DESIGN.md §7a and ADR-0007.

**Scope**
- `make clickhouse` / `make ch-client` using `clickhousectl`, data under `data/clickhouse/`; ClickHouse version pinned in the Makefile.
- DDL for `metrics.agg_daily_revenue` and its staging table.
- Dagster asset `clickhouse/agg_daily_revenue`: daily partitions, eager automation, DuckDB → Arrow → `clickhouse-connect` → `REPLACE PARTITION`.
- Asset check: row count and amount sums per partition match DuckLake; column lists match.
- `CLICKHOUSE_ENABLED` and `CLICKHOUSE_*` connection settings; assets excluded when disabled.
- CI job with a `clickhouse/clickhouse-server` service container.

**Acceptance**
- With ClickHouse running, `make backfill` fills `metrics.agg_daily_revenue` and every asset check passes.
- Landing late refunds for date D re-materializes D in ClickHouse, and only D.
- With `CLICKHOUSE_ENABLED` unset, Dagster loads and runs without ClickHouse installed.


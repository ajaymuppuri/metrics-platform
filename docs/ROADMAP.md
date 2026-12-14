# Roadmap

Implementation is split into PRs, each independently reviewable and green in CI. Trigger them in order; each lists its scope and acceptance criteria. See [DESIGN.md](DESIGN.md) for the architecture.

Dagster arrives early (PR 3) so the refresh loop can be watched from then on: drop synthetic files with `make drop`, and watch Dagster rebuild only the affected dates.

---

## PR 1 — Scaffold and compatibility spike ✅

**Done**
- Pinned stack in `uv.lock`; Makefile (`install`, `run`, `test`, `dbt`, `mf`, `lake-reset`, `reset`); CI workflow.
- `dbt/` dbt project with DuckLake (SQLite catalog) attached in `profiles.yml`.
- Spike model, semantic model and metric; `tests/test_dbt_ducklake.py` proves partitioned writes, single-day rebuilds (dbt microbatch), MetricFlow queries and concurrent reads.
- Finding: the SQLite catalog allows one writer at a time, so dbt uses one thread and Dagster must serialize lake writes (DESIGN.md §5).

## PR 2 — Synthetic data generator and `make drop`

**Scope**
- Seeded generator for plans, accounts, subscriptions, invoice lines (with discounts), refunds and credits, starting at `lake_start_date`.
- Writes Parquet batches to `data/landing/<table>/event_date=YYYY-MM-DD/batch-NNNN.parquet`; CSVs with the same columns are accepted too.
- `make generate`: the initial history (default 30 days, 1,000 accounts, fixed seed).
- `make drop`: one batch for the next day plus a few late refunds/credits for earlier dates; prints what changed. Options `DATE=`, `DAYS=`, `LATE=0`.
- `make undrop`: delete the last batch.
- `examples/landing/` CSV template for hand-written rows.

**Acceptance**
- Same seed and same sequence of drops → identical files.
- Unit tests for referential integrity and the late-data share.

## PR 3 — Dagster, raw loading and the dbt base layer

**Done early** (Dagster lineage PR, on the spike data): dbt seeds and models as Dagster assets keyed `layer/table` and grouped by layer; daily partitions from `lake_start_date` with single-run backfills; dbt tests as asset checks; the `lake_writer` pool limited to 1; telemetry off. Materialized from the UI.

**Scope**
- Raw ingestion assets: load one landing date into DuckLake `raw.*`, replacing that date (all files currently there).
- Landing sensor (on by default, every 30 s): new, changed or deleted files → materialize the matching raw partitions.
- dbt `base.*` models from generated data (replacing the spike), with `AutomationCondition.eager()` on the dbt assets.
- `make lake` (generate + materialize everything), `make lake-rebuild`; `make run` loads the real definitions. Spike model removed.

**Acceptance**
- `make drop` → within about a minute, only the touched dates rerun through raw → base, visible in the Dagster UI.
- `make undrop` → those dates rerun and the base rows go back.

## PR 4 — Core metrics layer, semantic layer and presentation

**Scope**
- `core_metrics.daily_revenue` (event_date × plan_tier × billing_interval × country), `core_metrics.metricflow_time_spine`.
- Semantic model and metrics: `gross_billed_revenue`, `discounts`, `credits`, `refunds`, `net_revenue` (derived) with governance `meta`.
- `presentation.daily_revenue`. All join the Dagster cascade automatically.
- Reconciliation test (core_metrics vs base); golden queries comparing MetricFlow output to hand-written SQL.
- `make metrics`: daily net revenue in the terminal.

**Acceptance**
- `mf validate-configs` passes; golden queries match exactly on the seeded dataset.
- A late refund from `make drop` changes that date's `net_revenue` and nothing else.

## PR 5 — Dagster orchestration

Folded into PR 3 and PR 4. The daily schedule (off by default) arrives with PR 3.

## PR 6 — Metrics API ✅ (on the spike metric)

**Done**
- `packages/metrics_api/`: `service.py` (MetricFlow adapter) and `app.py` (FastAPI) with every endpoint below; `make api`.
- Execution on its own DuckDB connection: lake attached read-only, one SELECT only, file access limited to `data/`, row cap and timeout. Structured errors.
- `tests/test_metrics_api.py` against the spike lake; governance `meta` (owner, synonyms, …) on `spike_revenue`.
- `make run` starts the API with ClickHouse and Dagster.
- Not yet: golden query for `net_revenue` (arrives with PR 4).

**Scope**
- FastAPI: `/health`, `/metrics`, `/metrics/{name}` (with lineage), `/dimensions`, `/query/compile`, `/query/run`.
- MetricFlow engine adapter module; read-only DuckLake attachment; row limit and timeout; structured errors.

**Acceptance**
- Contract tests for every endpoint on a tiny seeded lake.
- `/query/run` for `net_revenue` by day matches the golden query.

## PR 7 — MCP server and Claude setup ✅ (on the spike metric)

**Done**
- `packages/mcp_server/server.py` (MCP Python SDK 2, stdio) with the four tools; it calls `metrics_api/service.py` in-process, so Claude needs no running API (DESIGN.md §9).
- `make mcp`, `make mcp-register` (Claude Code), `make mcp-config` (desktop app); `docs/claude-setup.md`.
- `tests/test_mcp_server.py`: tools through the SDK client, in-process and over stdio. Synonym lookup is tested with `SR` → `spike_revenue`; "NR" → `net_revenue` waits for PR 4.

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
- A fresh clone reaches a working demo with `make install && make demo`.

## PR 9 — ClickHouse analysis sink (optional)

Copies the `core_metrics` tables into a local ClickHouse. See DESIGN.md §7a and ADR-0007. Split in two: 9a proves the ClickHouse mechanics in CI, 9b builds the sink on the spike table `core_metrics.spike_daily_revenue` (it doesn't need to wait for PR 4: `core_metrics.daily_revenue` gets its copy automatically once it exists).

### PR 9a — ClickHouse in CI and a spike on the copy mechanics (issue #21) ✅

**Done**
- CI runs the ClickHouse tests against `clickhouse/clickhouse-server:26.8.46.6`; they are required there and skip locally without a server.
- Findings (DESIGN.md §7a): the Arrow round-trip is exact; `REPLACE PARTITION` swaps one day idempotently; it **refuses** a stage without that day, so an empty day is handled with `DROP PARTITION`, which is safe even when the day has no data.

**Scope**
- CI: a `clickhouse/clickhouse-server` service container (pinned), with `CLICKHOUSE_*` settings passed to `make test`.
- `tests/conftest.py`: a ClickHouse client fixture (skips locally without a server, fails in CI) and a throwaway database per test.
- `tests/test_clickhouse_spike.py`: Arrow from DuckDB round-trips exactly; `REPLACE PARTITION` from a staging table swaps exactly one day, twice without duplicates; what `DROP PARTITION` and `REPLACE PARTITION` do on a day with no rows.

**Acceptance**
- CI green, with the ClickHouse tests run (not skipped); locally without ClickHouse they skip.
- Findings recorded in DESIGN.md §7a.

### PR 9b — ClickHouse sink (issue #22) ✅

**Done**
- `packages/orchestration/clickhouse_sink.py`: `copy_day` (lake day → Arrow → stage → `REPLACE PARTITION`, or `DROP PARTITION` for an empty day), `check_day`, and `load-all` for `make ch-load`.
- DDL per table in `packages/orchestration/clickhouse/core_metrics/`; today `spike_daily_revenue.sql`.
- Dagster: `clickhouse/core_metrics/<table>` for every daily `core_metrics` table (from the dbt manifest), daily partitions, `eager_any_day`, pool `clickhouse_writer`, check `matches_lake`. Loaded only with `CLICKHOUSE_ENABLED=1`, which `make run` / `make dagster` set from `CLICKHOUSE`.
- Tests: copy and check against ClickHouse in CI (`tests/test_clickhouse_sink.py`), the asset graph and DDL coverage (`tests/test_orchestration.py`), automation (`tests/test_auto_refresh.py`).

**Acceptance**
- With `make run` up and the starting history, `make ch-load` fills `core_metrics.spike_daily_revenue` in ClickHouse with daily totals 108.00, 460.00, 568.00, 39.00, 558.00, and every check passes.
- A day changed by `make drop` / `make undrop` is re-copied in ClickHouse by itself, and only that day.
- With `CLICKHOUSE=0`, Dagster loads and runs without ClickHouse installed.
- CI green, with the ClickHouse tests run.

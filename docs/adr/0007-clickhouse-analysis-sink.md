# ADR-0007: Local ClickHouse as an analysis sink for the core metrics layer

Status: Accepted (2026-12-09)

## Context
ClickHouse is wanted for ad-hoc analysis next to the platform, running locally so the "no remote calls" rule still holds. ClickHouse reads Iceberg, Delta Lake, Hudi and Paimon but not DuckLake, so it cannot query the lake in place; the data has to be copied.

## Decision
- Run open-source ClickHouse locally, installed and started with `clickhousectl`. It is not a Python dependency.
- Copy **only the core metrics layer** (`core_metrics` fact tables; `core_metrics.metricflow_time_spine` excluded) into a ClickHouse database also named `core_metrics`, so every table has the same `layer.entity` name in both places.
- Each `core_metrics` table gets a Dagster asset `clickhouse/core_metrics/<table>` downstream of it, sharing the daily partitions definition and using `AutomationCondition.eager()`. A rebuilt `event_date` in the lake therefore rebuilds the same date in ClickHouse, including late data.
- Each partition is written idempotently: DuckDB reads that `event_date` from a read-only lake attachment as Arrow, `clickhouse-connect` inserts it into a staging table, and `ALTER TABLE … REPLACE PARTITION` swaps it in atomically. A date with no rows drops the partition.
- An asset check compares row count and the sum of every amount column per partition between DuckLake and ClickHouse.
- The sink is optional: the ClickHouse assets are only loaded when `CLICKHOUSE_ENABLED=1`, so the platform runs without ClickHouse installed.
- MetricFlow, the Metrics API and the MCP server keep reading DuckLake. ClickHouse is for analysis only and is not a source of truth.

## Update (PR 9b, issue #22)
- The assets use the `eager_any_day` automation condition, not plain `AutomationCondition.eager()`: plain eager only acts on today's partition, so late data for earlier days would never be copied (the same reason the dbt assets use it).
- They run in a `clickhouse_writer` pool (one at a time: copies of a table share its staging table), not `lake_writer`: they only read the lake.
- A day with no rows is dropped, because `REPLACE PARTITION` refuses an empty source (PR 9a).
- The first load is `make ch-load`, not `make lake`: `make lake` refuses to run while services (ClickHouse included) are up, and Dagster doesn't copy days that were built before the asset existed.
- The target database is configurable (`CLICKHOUSE_DATABASE`, default `core_metrics`), so tests use a throwaway one.

## Alternatives considered
- All layers, or base tables: more freedom to slice, but more data to copy and a second copy of row-level data. Rejected; core metrics only.
- Pointing ClickHouse at DuckLake's Parquet files: without the catalog it cannot tell live files from old snapshot files.
- DuckDB's `clickhouse_scanner` community extension: cleaner SQL, but a community extension whose support for DuckDB 1.5.6 is not confirmed. Can replace the Python client later.
- ClickHouse Cloud: a free trial exists, but it is remote. The host is configurable, so it remains possible without a code change.
- ClickHouse as a second MetricFlow engine: bigger change with two possible sources of truth. Deferred.

## Consequences
- One new Python dependency (`clickhouse-connect`) and one external local service.
- ClickHouse can only be sliced by the rollup's dimensions, the same limit the metrics have.
- Adding a column to a `core_metrics` model means updating its ClickHouse DDL in the same PR; the asset check fails on column mismatch.

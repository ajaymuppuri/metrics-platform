# ADR-0002: DuckLake with a SQLite catalog as the local lake

Status: Accepted (2026-12-08)

## Context
We need a local lake that DuckDB can query, that supports partitioned tables with safe overwrites, and that several local processes can use at the same time: Dagster/dbt write while the Metrics API and MCP server read.

## Decision
Use **DuckLake** (Parquet data files plus a catalog database) with a **SQLite** catalog at `data/catalog.sqlite` and data under `data/lake/`. Event tables are partitioned by `event_date`. Readers attach read-only.

## Alternatives considered
- Hive-partitioned Parquet + DuckDB views: transparent, but no ACID or snapshots.
- A single `.duckdb` file: simplest, but one writer process locks out readers.
- DuckLake with a DuckDB-file catalog: limited to a single client.
- DuckLake with Postgres in Docker: most robust concurrency, but adds Docker.
- Iceberg with a local catalog: mirrors production stacks, but local DuckDB Iceberg writes have more moving parts.

## Consequences
- Snapshots and time travel come for free (useful for debugging late-data rebuilds).
- SQLite serializes catalog writes; writer jobs run with concurrency 1.
- Moving to Postgres later is a catalog migration, not a data rewrite.

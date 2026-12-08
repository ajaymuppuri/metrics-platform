# ADR-0003: Python dbt-core (v1) over dbt v2, and the upgrade path

Status: Accepted (2026-12-08)

## Context
dbt v2 (the Rust engine) has native DuckLake support through `catalogs.yml` with per-model `catalog_name`, a bundled DuckDB and column-level lineage. The Python dbt-duckdb adapter attaches DuckLake through the profile's `attach` block instead.

MetricFlow's local CLI and library (`dbt-metricflow`) depend on Python dbt-core (`>=1.11,<1.13` as of MetricFlow 0.212). In dbt v2, MetricFlow commands are embedded only when connected to dbt platform; without it, dbt's docs say to install MetricFlow separately, which brings Python dbt-core back in.

## Decision
Use **dbt-core 1.12 + dbt-duckdb**, with DuckLake attached in `profiles.yml`. One dbt engine, one DuckDB version, one attach config.

## Alternatives considered
- dbt v2 for builds plus `mf` for metrics: two engines, two DuckDB versions and two attach configs that must stay aligned.

## Consequences
- We give up v2 conveniences (declarative catalogs, column-level lineage) for now.
- **Upgrade path:** the DuckLake data and catalog are engine-agnostic. Moving to v2 means replacing the profile `attach` with `catalogs.yml`, adding `catalog_name` to models and enabling `use_catalogs_v2`. No data migration. Revisit when MetricFlow runs on dbt v2 locally without dbt platform.

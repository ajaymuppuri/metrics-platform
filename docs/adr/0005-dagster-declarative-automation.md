# ADR-0005: Dagster daily partitions with declarative automation and a late-data sensor

Status: Accepted (2026-12-08)

## Context
When a base partition changes (a new day or late refunds for an older day), exactly the affected downstream partitions must rebuild, with lineage visible.

## Decision
- One `DailyPartitionsDefinition` shared by all event-dated assets.
- The landing asset runs on a daily cron (Europe/Berlin).
- A sensor detects landing partitions whose files changed and requests materialization of those raw partitions.
- dbt models are Dagster assets (`@dbt_assets`); each run passes the partition window as `--event-time-start` / `--event-time-end` to dbt microbatch models.
- dbt assets use `AutomationCondition.eager()` so changes cascade base → core_metrics → presentation for the affected dates only.
- dbt tests surface as asset checks.

## Alternatives considered
- Daily job with a fixed lookback window: simpler, but rebuilds dates that did not change and misses corrections older than the window.
- Manual materialization only.

## Consequences
- Rebuilds are minimal and auditable per partition.
- Requires the dbt partition contract: every partitioned model is a dbt microbatch model that rewrites exactly the days in the window.
- The SQLite DuckLake catalog allows one writer at a time (found in the PR 1 spike), so lake-writing runs share a concurrency pool of 1.

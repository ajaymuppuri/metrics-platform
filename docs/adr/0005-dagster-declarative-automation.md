# ADR-0005: Dagster daily partitions with declarative automation and a late-data sensor

Status: Accepted (2026-12-08)

## Context
When a base partition changes (a new day or late refunds for an older day), exactly the affected downstream partitions must rebuild, with lineage visible.

## Decision
- One `DailyPartitionsDefinition` shared by all event-dated assets.
- The landing asset runs on a daily cron (Europe/Berlin).
- A sensor detects landing partitions whose files changed and requests materialization of those raw partitions.
- dbt models are Dagster assets (`@dbt_assets`); each run passes the partition window as `min_date`/`max_date` vars.
- dbt assets use `AutomationCondition.eager()` so changes cascade base → agg → presentation for the affected dates only.
- dbt tests surface as asset checks.

## Alternatives considered
- Daily job with a fixed lookback window: simpler, but rebuilds dates that did not change and misses corrections older than the window.
- Manual materialization only.

## Consequences
- Rebuilds are minimal and auditable per partition.
- Requires the dbt partition contract: every partitioned model rewrites exactly the `[min_date, max_date)` range.

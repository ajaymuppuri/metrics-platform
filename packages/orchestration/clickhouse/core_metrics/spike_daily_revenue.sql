-- ClickHouse copy of the lake table core_metrics.spike_daily_revenue (DESIGN.md §7a).
-- Column types follow dbt/models/core_metrics/core_metrics_spike_daily_revenue.sql:
-- revenue_eur is decimal(18, 2) and events is count(*), a BIGINT in DuckDB.
-- {database} is CLICKHOUSE_DATABASE (default core_metrics); tests use a throwaway one.
-- Change a column in the dbt model, change it here in the same PR: the matches_lake check
-- fails when the column lists differ.

CREATE DATABASE IF NOT EXISTS {database};

CREATE TABLE IF NOT EXISTS {database}.spike_daily_revenue (
    event_date  Date,
    plan_tier   LowCardinality(String),
    revenue_eur Decimal(18, 2),
    events      Int64
) ENGINE = MergeTree
PARTITION BY event_date
ORDER BY (event_date, plan_tier);

-- Same structure, engine and partition key: REPLACE PARTITION requires it.
CREATE TABLE IF NOT EXISTS {database}._stage_spike_daily_revenue AS {database}.spike_daily_revenue;

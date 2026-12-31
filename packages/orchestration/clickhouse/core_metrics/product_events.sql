-- ClickHouse copy of the lake table core_metrics.product_events (DESIGN.md §7a).
-- Column types follow dbt/models/core_metrics/core_metrics_product_events.sql.
-- {database} is CLICKHOUSE_DATABASE (default core_metrics); tests use a throwaway one.
-- Change a column in the dbt model, change it here in the same PR: the matches_lake check
-- fails when the column lists differ.

CREATE DATABASE IF NOT EXISTS {database};

CREATE TABLE IF NOT EXISTS {database}.product_events (
    event_date   Date,
    event_time   DateTime64(6, 'UTC'),
    event_id     String,
    event_type   LowCardinality(String),
    page         LowCardinality(String),
    element      LowCardinality(String),
    account_id   String,
    org_id       String,
    org_name     String,
    country_code LowCardinality(String),
    region       LowCardinality(String),
    plan_tier    LowCardinality(String)
) ENGINE = MergeTree
PARTITION BY event_date
ORDER BY (event_date, org_id, page, event_type, event_id);

-- Same structure, engine and partition key: REPLACE PARTITION requires it.
CREATE TABLE IF NOT EXISTS {database}._stage_product_events AS {database}.product_events;

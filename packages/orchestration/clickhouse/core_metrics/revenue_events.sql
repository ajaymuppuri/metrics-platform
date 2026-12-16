-- ClickHouse copy of the lake table core_metrics.revenue_events (DESIGN.md §7a).
-- Column types follow dbt/models/core_metrics/core_metrics_revenue_events.sql: amount and
-- amount_eur are decimal(18, 2), eur_per_unit is decimal(18, 6), counts_in_net_revenue is a
-- boolean; the rest are text.
-- {database} is CLICKHOUSE_DATABASE (default core_metrics); tests use a throwaway one.
-- Change a column in the dbt model, change it here in the same PR: the matches_lake check
-- fails when the column lists differ.

CREATE DATABASE IF NOT EXISTS {database};

CREATE TABLE IF NOT EXISTS {database}.revenue_events (
    event_date            Date,
    event_type            LowCardinality(String),
    event_id              String,
    account_id            String,
    parent_org_id         String,
    org_id                String,
    org_name              String,
    country_code          LowCardinality(String),
    region                LowCardinality(String),
    plan_tier             LowCardinality(String),
    billing_interval      LowCardinality(String),
    payment_method        LowCardinality(String),
    currency              LowCardinality(String),
    amount                Decimal(18, 2),
    eur_per_unit          Decimal(18, 6),
    amount_eur            Decimal(18, 2),
    counts_in_net_revenue Bool
) ENGINE = MergeTree
PARTITION BY event_date
ORDER BY (event_date, org_id, country_code, event_type, event_id);

-- Same structure, engine and partition key: REPLACE PARTITION requires it.
CREATE TABLE IF NOT EXISTS {database}._stage_revenue_events AS {database}.revenue_events;

-- ClickHouse copy of the lake table core_metrics.daily_revenue (DESIGN.md §7a).
-- Column types follow dbt/models/core_metrics/core_metrics_daily_revenue.sql: the amounts are
-- decimal(18, 2) and the counts are count(*) filters, BIGINT in DuckDB.
-- {database} is CLICKHOUSE_DATABASE (default core_metrics); tests use a throwaway one.
-- Change a column in the dbt model, change it here in the same PR: the matches_lake check
-- fails when the column lists differ.

CREATE DATABASE IF NOT EXISTS {database};

CREATE TABLE IF NOT EXISTS {database}.daily_revenue (
    event_date             Date,
    parent_org_id          String,
    org_id                 String,
    org_name               String,
    country_code           LowCardinality(String),
    region                 LowCardinality(String),
    plan_tier              LowCardinality(String),
    billing_interval       LowCardinality(String),
    payment_method         LowCardinality(String),
    currency               LowCardinality(String),
    gross_billed_eur       Decimal(18, 2),
    purchases_eur          Decimal(18, 2),
    discounts_eur          Decimal(18, 2),
    credits_eur            Decimal(18, 2),
    refunds_eur            Decimal(18, 2),
    lost_chargebacks_eur   Decimal(18, 2),
    chargeback_fees_eur    Decimal(18, 2),
    gross_billed_local     Decimal(18, 2),
    purchases_local        Decimal(18, 2),
    discounts_local        Decimal(18, 2),
    credits_local          Decimal(18, 2),
    refunds_local          Decimal(18, 2),
    lost_chargebacks_local Decimal(18, 2),
    chargeback_fees_local  Decimal(18, 2),
    invoice_lines          Int64,
    purchases              Int64,
    card_payments          Int64,
    chargebacks_opened     Int64,
    chargebacks_lost       Int64,
    chargebacks_won        Int64
) ENGINE = MergeTree
PARTITION BY event_date
ORDER BY (event_date, org_id, country_code, plan_tier, billing_interval, payment_method, currency);

-- Same structure, engine and partition key: REPLACE PARTITION requires it.
CREATE TABLE IF NOT EXISTS {database}._stage_daily_revenue AS {database}.daily_revenue;

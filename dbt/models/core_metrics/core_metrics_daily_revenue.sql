{#
  core_metrics: the daily rollup of revenue_events (a within-layer ref, the one exception to
  "core_metrics reads base only"; see the layer README). All amounts are positive: discounts,
  credits, refunds, lost chargebacks and fees are subtracted by the metric, not by the sign.
  Partitioned by event_date; each run rebuilds whole days.
#}
{{
  config(
    materialized='incremental',
    incremental_strategy='microbatch',
    event_time='event_date',
    batch_size='day',
    begin=var('lake_start_date'),
    lookback=0,
    partitioned_by=['event_date'],
  )
}}

select
    event_date,
    parent_org_id,
    org_id,
    org_name,
    country_code,
    region,
    plan_tier,
    billing_interval,
    payment_method,
    currency,

    coalesce(sum(amount_eur) filter (where event_type = 'invoice_line'), 0)::decimal(18, 2) as gross_billed_eur,
    coalesce(sum(amount_eur) filter (where event_type = 'purchase'), 0)::decimal(18, 2) as purchases_eur,
    -coalesce(sum(amount_eur) filter (where event_type = 'discount'), 0)::decimal(18, 2) as discounts_eur,
    -coalesce(sum(amount_eur) filter (where event_type = 'credit'), 0)::decimal(18, 2) as credits_eur,
    -coalesce(sum(amount_eur) filter (where event_type = 'refund'), 0)::decimal(18, 2) as refunds_eur,
    -coalesce(sum(amount_eur) filter (where event_type = 'chargeback_lost'), 0)::decimal(18, 2) as lost_chargebacks_eur,
    -coalesce(sum(amount_eur) filter (where event_type = 'chargeback_fee'), 0)::decimal(18, 2) as chargeback_fees_eur,

    coalesce(sum(amount) filter (where event_type = 'invoice_line'), 0)::decimal(18, 2) as gross_billed_local,
    coalesce(sum(amount) filter (where event_type = 'purchase'), 0)::decimal(18, 2) as purchases_local,
    -coalesce(sum(amount) filter (where event_type = 'discount'), 0)::decimal(18, 2) as discounts_local,
    -coalesce(sum(amount) filter (where event_type = 'credit'), 0)::decimal(18, 2) as credits_local,
    -coalesce(sum(amount) filter (where event_type = 'refund'), 0)::decimal(18, 2) as refunds_local,
    -coalesce(sum(amount) filter (where event_type = 'chargeback_lost'), 0)::decimal(18, 2) as lost_chargebacks_local,
    -coalesce(sum(amount) filter (where event_type = 'chargeback_fee'), 0)::decimal(18, 2) as chargeback_fees_local,

    count(*) filter (where event_type = 'invoice_line') as invoice_lines,
    count(*) filter (where event_type = 'purchase') as purchases,
    count(*) filter (where event_type = 'card_payment') as card_payments,
    count(*) filter (where event_type = 'chargeback_opened') as chargebacks_opened,
    count(*) filter (where event_type = 'chargeback_lost') as chargebacks_lost,
    count(*) filter (where event_type = 'chargeback_won') as chargebacks_won
from {{ ref('core_metrics_revenue_events') }}
group by event_date, parent_org_id, org_id, org_name, country_code, region, plan_tier, billing_interval,
    payment_method, currency

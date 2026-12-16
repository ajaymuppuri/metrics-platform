{#
  presentation: report-ready revenue, one row per day and business unit (org), with net revenue (NR)
  and its components in EUR. Reads core_metrics.daily_revenue only; recomputable, not a source of
  truth. The NR formula is the metric's: gross + purchases - discounts - credits - refunds - lost
  chargebacks (core_metrics amounts are positive). Chargeback fees are shown, not part of NR.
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
    sum(gross_billed_eur)::decimal(18, 2) as gross_billed_eur,
    sum(purchases_eur)::decimal(18, 2) as purchases_eur,
    sum(discounts_eur)::decimal(18, 2) as discounts_eur,
    sum(credits_eur)::decimal(18, 2) as credits_eur,
    sum(refunds_eur)::decimal(18, 2) as refunds_eur,
    sum(lost_chargebacks_eur)::decimal(18, 2) as lost_chargebacks_eur,
    sum(gross_billed_eur + purchases_eur - discounts_eur - credits_eur - refunds_eur - lost_chargebacks_eur)::decimal(18, 2)
        as net_revenue_eur,
    sum(chargeback_fees_eur)::decimal(18, 2) as chargeback_fees_eur
from {{ ref('core_metrics_daily_revenue') }}
group by event_date, parent_org_id, org_id, org_name

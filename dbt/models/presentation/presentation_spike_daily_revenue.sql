{#
  presentation: report-ready, one row per day with a column per plan tier.
  Reads core_metrics only. Recomputable at any time; not a source of truth.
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
    coalesce(sum(revenue_eur) filter (where plan_tier = 'starter'), 0)::decimal(18, 2) as starter_eur,
    coalesce(sum(revenue_eur) filter (where plan_tier = 'pro'), 0)::decimal(18, 2) as pro_eur,
    coalesce(sum(revenue_eur) filter (where plan_tier = 'enterprise'), 0)::decimal(18, 2) as enterprise_eur,
    sum(revenue_eur)::decimal(18, 2) as total_eur
from {{ ref('core_metrics_spike_daily_revenue') }}
group by event_date

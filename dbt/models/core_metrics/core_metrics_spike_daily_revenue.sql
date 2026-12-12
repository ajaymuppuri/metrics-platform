{#
  Spike model: proves a microbatch model on DuckLake, partitioned by event_date.
  Each run rebuilds whole days: delete that day's rows, insert the recomputed ones.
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
    plan_tier,
    sum(amount_eur)::decimal(18, 2) as revenue_eur,
    count(*) as events
from {{ ref('base_spike_events') }}
group by event_date, plan_tier

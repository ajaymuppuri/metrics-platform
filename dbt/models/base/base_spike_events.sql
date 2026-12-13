{#
  base: cleaned and typed, one row per event. Reads raw only.
  - types: event_id -> integer, amount_eur text -> decimal(18,2)
  - names: plan_tier trimmed and lower-cased ('Pro', ' Starter' -> pro, starter)
  - duplicates: an event sent in more than one batch is kept once, from the latest batch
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

with latest_per_event as (
    select *
    from {{ source('raw', 'spike_events') }}
    qualify row_number() over (partition by event_id order by _batch desc) = 1
)

select
    cast(event_id as integer) as event_id,
    event_date,
    lower(trim(plan_tier)) as plan_tier,
    cast(amount_eur as decimal(18, 2)) as amount_eur
from latest_per_event

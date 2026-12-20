{#
  base: experiment exposures, one row per event_id (event_date = the UTC day of event_time).
  Landed by the exp-assignments app (ADR-0009), not the generator.
  - types: event_time text '2026-11-01T09:00:00Z' -> timestamp (UTC, no time zone)
  - names: text trimmed; experiment and variant keep the app's spelling
  - duplicates: an event sent more than once is kept once, from the latest batch
    (then the latest file and the row's own values, so the pick is deterministic)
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
    from {{ source('raw', 'exposures') }}
    qualify row_number() over (
        partition by trim(event_id)
        order by _batch desc, _file desc, event_time desc, experiment desc, variant desc,
            visitor_id desc
    ) = 1
)

select
    trim(event_id) as event_id,
    strptime(trim(event_time), '%Y-%m-%dT%H:%M:%SZ')::timestamp as event_time,
    event_date,
    trim(experiment) as experiment,
    trim(variant) as variant,
    trim(visitor_id) as visitor_id
from latest_per_event

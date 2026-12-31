{#
  base: page views and clicks in the product, one row per event_id (event_date = the UTC day of
  event_time).
  - types: event_time text '2026-11-01T09:00:00Z' -> timestamp (UTC, no time zone)
  - an empty element (a page view) is NULL
  - duplicates: an event sent more than once is kept once, from the latest batch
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
    from {{ source('raw', 'product_events') }}
    qualify row_number() over (partition by trim(event_id) order by _batch desc) = 1
)

select
    trim(event_id) as event_id,
    strptime(trim(event_time), '%Y-%m-%dT%H:%M:%SZ')::timestamp as event_time,
    event_date,
    trim(account_id) as account_id,
    lower(trim(event_type)) as event_type,
    lower(trim(page)) as page,
    nullif(lower(trim(element)), '') as element
from latest_per_event

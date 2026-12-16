{#
  base: EUR per one unit of each currency, one row per day and currency (event_date = rate_date).
  - types: eur_per_unit text -> decimal(18,6); currency trimmed and upper-cased
  - duplicates: a rate sent more than once is kept once, from the latest batch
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

with latest_per_row as (
    select *
    from {{ source('raw', 'fx_rates') }}
    qualify row_number() over (partition by event_date, upper(trim(currency)) order by _batch desc) = 1
)

select
    event_date,
    upper(trim(currency)) as currency,
    cast(trim(eur_per_unit) as decimal(18, 6)) as eur_per_unit
from latest_per_row

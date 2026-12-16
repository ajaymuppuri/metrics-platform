{#
  base: credits, one row per credit (event_date = credit_date; some arrive days late).
  - types: amount text (maybe with a comma decimal) -> decimal(18,2); currency upper-cased
  - duplicates: a credit sent more than once is kept once, from the latest batch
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
    from {{ source('raw', 'credits') }}
    qualify row_number() over (partition by trim(credit_id) order by _batch desc) = 1
)

select
    trim(credit_id) as credit_id,
    trim(account_id) as account_id,
    event_date,
    upper(trim(currency)) as currency,
    cast(replace(trim(amount), ',', '.') as decimal(18, 2)) as amount,
    lower(trim(reason)) as reason
from latest_per_row

{#
  base: payments of invoices and purchases, one row per payment (event_date = payment_date).
  - names: source_type and method trimmed and lower-cased; currency upper-cased
  - types: amount text (maybe with a comma decimal) -> decimal(18,2)
  - duplicates: a payment sent more than once is kept once, from the latest batch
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
    from {{ source('raw', 'payments') }}
    qualify row_number() over (partition by trim(payment_id) order by _batch desc) = 1
)

select
    trim(payment_id) as payment_id,
    trim(account_id) as account_id,
    event_date,
    lower(trim(source_type)) as source_type,
    trim(source_id) as source_id,
    lower(trim(method)) as method,
    upper(trim(currency)) as currency,
    cast(replace(trim(amount), ',', '.') as decimal(18, 2)) as amount
from latest_per_row

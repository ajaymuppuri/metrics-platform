{#
  base: one-off purchases, one row per purchase (event_date = purchase_date).
  - types: amount text (maybe with a comma decimal) -> decimal(18,2); currency trimmed and upper-cased
  - duplicates: a purchase sent more than once is kept once, from the latest batch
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
    from {{ source('raw', 'purchases') }}
    qualify row_number() over (partition by trim(purchase_id) order by _batch desc) = 1
)

select
    trim(purchase_id) as purchase_id,
    trim(account_id) as account_id,
    event_date,
    trim(product) as product,
    upper(trim(currency)) as currency,
    cast(replace(trim(amount), ',', '.') as decimal(18, 2)) as amount
from latest_per_row

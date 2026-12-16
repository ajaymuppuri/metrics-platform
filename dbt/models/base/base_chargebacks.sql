{#
  base: chargebacks, one row per status change (opened, won, lost). event_date = payment_date,
  the date of the original card payment (ADR-0008), not the day the status changed.
  - names: status trimmed and lower-cased; currency upper-cased
  - types: amount and fee text (maybe with a comma decimal) -> decimal(18,2)
  - duplicates: a status change sent more than once is kept once, from the latest batch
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
    from {{ source('raw', 'chargebacks') }}
    qualify row_number() over (partition by trim(chargeback_id), lower(trim(status)) order by _batch desc) = 1
)

select
    trim(chargeback_id) as chargeback_id,
    trim(payment_id) as payment_id,
    trim(account_id) as account_id,
    event_date,
    cast(status_date as date) as status_date,
    lower(trim(status)) as status,
    upper(trim(currency)) as currency,
    cast(replace(trim(amount), ',', '.') as decimal(18, 2)) as amount,
    cast(replace(trim(fee), ',', '.') as decimal(18, 2)) as fee
from latest_per_row

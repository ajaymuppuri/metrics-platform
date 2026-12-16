{#
  base: invoice lines, one row per line (event_date = invoice_date).
  - types: amounts text (maybe with a comma decimal) -> decimal(18,2); currency trimmed and upper-cased
  - duplicates: a line re-sent in a later batch is kept once, from the latest batch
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
    from {{ source('raw', 'invoice_lines') }}
    qualify row_number() over (partition by trim(invoice_line_id) order by _batch desc) = 1
)

select
    trim(invoice_line_id) as invoice_line_id,
    trim(invoice_id) as invoice_id,
    trim(subscription_id) as subscription_id,
    trim(account_id) as account_id,
    event_date,
    upper(trim(currency)) as currency,
    cast(replace(trim(amount), ',', '.') as decimal(18, 2)) as amount,
    cast(replace(trim(discount_amount), ',', '.') as decimal(18, 2)) as discount_amount
from latest_per_row

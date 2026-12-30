{#
  base: releases of the product, one row per change_id. Whole table, built from every raw day.
  - an empty org_id (released to every business unit) is NULL
  - duplicates: a change sent more than once is kept once, from the latest batch
#}
with latest_per_change as (
    select *
    from {{ source('raw', 'product_changes') }}
    qualify row_number() over (partition by trim(change_id) order by _batch desc) = 1
)

select
    trim(change_id) as change_id,
    event_date,
    lower(trim(page)) as page,
    nullif(trim(org_id), '') as org_id,
    trim(description) as description
from latest_per_change

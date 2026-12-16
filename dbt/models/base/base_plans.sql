{#
  base: plans, one row per plan. Whole table (the latest batch is the table).
  - names: tier and interval trimmed and lower-cased, currency upper-cased
  - types: list_price text (maybe with a comma decimal) -> decimal(18,2)
#}
select
    trim(plan_id) as plan_id,
    lower(trim(plan_tier)) as plan_tier,
    lower(trim(billing_interval)) as billing_interval,
    upper(trim(currency)) as currency,
    cast(replace(trim(list_price), ',', '.') as decimal(18, 2)) as list_price
from {{ source('raw', 'plans') }}

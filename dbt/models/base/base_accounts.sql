{#
  base: customer accounts, the latest version of each account. Whole table, built from every raw
  day (not microbatch): a day of revenue needs the account whenever it was created.
  - duplicates: an account sent more than once is kept once, from the latest batch
#}
with latest_per_account as (
    select *
    from {{ source('raw', 'accounts') }}
    qualify row_number() over (partition by trim(account_id) order by _batch desc) = 1
)

select
    trim(account_id) as account_id,
    trim(org_id) as org_id,
    upper(trim(country_code)) as country_code,
    trim(company_name) as company_name,
    lower(trim(payment_method)) as payment_method,
    cast(created_date as date) as created_date
from latest_per_account

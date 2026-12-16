{#
  base: subscriptions, the latest state of each subscription. Whole table, built from every raw
  day (not microbatch): a day of revenue needs the plan whenever the subscription changed.
  - duplicates: one row per subscription: the latest change (changed_date), then the latest batch
#}
with latest_per_subscription as (
    select *
    from {{ source('raw', 'subscriptions') }}
    qualify row_number() over (
        partition by trim(subscription_id) order by cast(changed_date as date) desc, _batch desc
    ) = 1
)

select
    trim(subscription_id) as subscription_id,
    trim(account_id) as account_id,
    trim(plan_id) as plan_id,
    cast(started_date as date) as started_date,
    cast(nullif(trim(cancelled_date), '') as date) as cancelled_date,
    cast(changed_date as date) as changed_date
from latest_per_subscription

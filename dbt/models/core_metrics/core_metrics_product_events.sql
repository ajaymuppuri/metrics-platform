{#
  core_metrics: one row per page view or click, with the account's unit, country, region and plan
  on that day, by the same rules as in revenue_events (ADR-0014).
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

with active_subscription as (
    select e.event_id, s.plan_id
    from {{ ref('base_product_events') }} as e
    inner join {{ ref('base_subscriptions') }} as s
        on s.account_id = e.account_id
        and e.event_date >= s.started_date
        and (s.cancelled_date is null or e.event_date <= s.cancelled_date)
    qualify row_number() over (partition by e.event_id order by s.started_date desc, s.subscription_id) = 1
)

select
    e.event_date,
    e.event_time,
    e.event_id,
    e.event_type,
    e.page,
    coalesce(e.element, 'none') as element,
    e.account_id,
    a.org_id,
    o.name as org_name,
    a.country_code,
    c.region,
    coalesce(p.plan_tier, 'none') as plan_tier
from {{ ref('base_product_events') }} as e
left join {{ ref('base_accounts') }} as a on a.account_id = e.account_id
left join {{ ref('base_organizations') }} as o on o.org_id = a.org_id
left join {{ ref('base_countries') }} as c on c.country_code = a.country_code
left join active_subscription as act on act.event_id = e.event_id
left join {{ ref('base_plans') }} as p on p.plan_id = act.plan_id

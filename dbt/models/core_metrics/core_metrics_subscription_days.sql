{#
  core_metrics: one row per subscription and day, from the day it started to the latest day of the
  lake (ADR-0015), with its yearly list price that day in EUR.
  - active: from started_date up to the day before cancelled_date. A plan change ends one
    subscription and starts another on the same day, so an account never counts twice.
  - arr_eur: the plan's list price for a year (a monthly price x 12) at that day's rate; 0 once the
    subscription has ended. Those rows stay, so that the last day of a period is there for every
    breakdown, also for one whose subscriptions have all ended.
  The days come from base.fx_rates, which has every day of the lake. A subscription without a
  rate or a plan has no arr_eur, which fails the build.
  A whole table, not microbatch: a subscription's row in base is its latest state, so every build
  gives all days as they are known now.
#}
{{ config(materialized='table') }}

with priced as (
    select
        s.subscription_id,
        s.account_id,
        s.started_date,
        s.cancelled_date,
        p.plan_tier,
        p.billing_interval,
        p.currency,
        case p.billing_interval
            when 'monthly' then p.list_price * 12
            when 'annual' then p.list_price
        end as yearly_price
    from {{ ref('base_subscriptions') }} as s
    left join {{ ref('base_plans') }} as p on p.plan_id = s.plan_id
),

days as (
    select
        priced.*,
        lake_days.event_date,
        f.eur_per_unit,
        priced.cancelled_date is null or lake_days.event_date < priced.cancelled_date as active
    from priced
    inner join (select distinct event_date from {{ ref('base_fx_rates') }}) as lake_days
        on lake_days.event_date >= priced.started_date
    left join {{ ref('base_fx_rates') }} as f
        on f.event_date = lake_days.event_date
        and f.currency = priced.currency
)

select
    d.event_date,
    d.subscription_id,
    d.account_id,
    o.parent_org_id,
    a.org_id,
    o.name as org_name,
    a.country_code,
    c.region,
    d.plan_tier,
    d.billing_interval,
    d.currency,
    d.active,
    case when d.active then round(d.yearly_price * d.eur_per_unit, 2) else 0 end::decimal(18, 2) as arr_eur
from days as d
left join {{ ref('base_accounts') }} as a on a.account_id = d.account_id
left join {{ ref('base_organizations') }} as o on o.org_id = a.org_id
left join {{ ref('base_countries') }} as c on c.country_code = a.country_code

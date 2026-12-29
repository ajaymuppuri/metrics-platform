{#
  Data test: net revenue calculated a second time, straight from raw, for every day, country and
  plan tier (ADR-0012). Returns the ones where the table says something else.

  It follows the rules of ADR-0008 but uses no model, so a mistake in one shows up here. Don't
  replace a part of it with a ref: it would then repeat that model's mistake.

  Arguments: `net_revenue`, the expression for a row's net revenue in the tested table.

  With --event-time-start/--event-time-end, as Dagster builds, it checks those days only. Other
  days may have new raw rows that wait for their own build.
#}
{% test net_revenue_matches_raw(model, net_revenue) %}
{{ config(meta={'only_built_days': true}) }}
{#- Not source(): dbt would then run this test whenever it builds anything from raw, also when the
    tested table isn't part of that build. #}
{% set raw = model.database ~ '.raw' %}
{% set amount = "replace(trim(%s), ',', '.')::decimal(18, 2)" %}

with lines as (
    select distinct on (trim(invoice_line_id)) *
    from {{ raw }}.invoice_lines
    order by trim(invoice_line_id), _batch desc
),

purchases as (
    select distinct on (trim(purchase_id)) *
    from {{ raw }}.purchases
    order by trim(purchase_id), _batch desc
),

refunds as (
    select distinct on (trim(refund_id)) *
    from {{ raw }}.refunds
    order by trim(refund_id), _batch desc
),

credits as (
    select distinct on (trim(credit_id)) *
    from {{ raw }}.credits
    order by trim(credit_id), _batch desc
),

lost_chargebacks as (
    select distinct on (trim(chargeback_id)) *
    from {{ raw }}.chargebacks
    where lower(trim(status)) = 'lost'
    order by trim(chargeback_id), _batch desc
),

rates as (
    select distinct on (event_date, upper(trim(currency)))
        event_date, upper(trim(currency)) as currency,
        replace(trim(eur_per_unit), ',', '.')::decimal(18, 6) as eur_per_unit
    from {{ raw }}.fx_rates
    order by event_date, upper(trim(currency)), _batch desc
),

accounts as (
    select distinct on (trim(account_id)) *
    from {{ raw }}.accounts
    order by trim(account_id), _batch desc
),

subscriptions as (
    select distinct on (trim(subscription_id))
        trim(subscription_id) as subscription_id, trim(account_id) as account_id,
        trim(plan_id) as plan_id, started_date::date as started_date,
        nullif(trim(cancelled_date), '')::date as cancelled_date
    from {{ raw }}.subscriptions
    order by trim(subscription_id), changed_date::date desc, _batch desc
),

money as (
    select event_date, account_id, subscription_id, currency, {{ amount % 'amount' }} as amount from lines
    union all
    select event_date, account_id, subscription_id, currency, -{{ amount % 'discount_amount' }} from lines
    union all
    select event_date, account_id, null, currency, {{ amount % 'amount' }} from purchases
    union all
    select event_date, account_id, null, currency, -{{ amount % 'amount' }} from refunds
    union all
    select event_date, account_id, null, currency, -{{ amount % 'amount' }} from credits
    union all
    select event_date, account_id, null, currency, -{{ amount % 'amount' }} from lost_chargebacks
),

-- the plan: the invoiced subscription's, or that of the latest one active on the day
planned as (
    select
        money.*,
        case when subscription_id is not null
            then (select s.plan_id from subscriptions as s where s.subscription_id = trim(money.subscription_id))
            else (
                select s.plan_id
                from subscriptions as s
                where s.account_id = trim(money.account_id)
                    and money.event_date between s.started_date and coalesce(s.cancelled_date, money.event_date)
                order by s.started_date desc, s.subscription_id
                limit 1
            )
        end as plan_id
    from money
),

compared as (
    select
        m.event_date,
        upper(trim(a.country_code)) as country_code,
        coalesce(lower(trim(p.plan_tier)), 'none') as plan_tier,
        round(m.amount * r.eur_per_unit, 2) as from_raw,
        0 as in_table
    from planned as m
    left join rates as r on r.event_date = m.event_date and r.currency = upper(trim(m.currency))
    left join accounts as a on trim(a.account_id) = trim(m.account_id)
    left join {{ raw }}.plans as p on trim(p.plan_id) = m.plan_id

    union all
    select event_date, country_code, plan_tier, 0, {{ net_revenue }}
    from {{ model }}
)

select event_date, country_code, plan_tier, sum(from_raw) as from_raw, sum(in_table) as in_table
from compared
where event_date >= '{{ var("lake_start_date") }}'
{%- if invocation_args_dict.event_time_start %}
    and event_date >= '{{ (invocation_args_dict.event_time_start | string)[:10] }}'
{%- endif %}
{%- if invocation_args_dict.event_time_end %}
    and event_date < '{{ (invocation_args_dict.event_time_end | string)[:10] }}'
{%- endif %}
group by all
having sum(from_raw) is distinct from sum(in_table)
{% endtest %}

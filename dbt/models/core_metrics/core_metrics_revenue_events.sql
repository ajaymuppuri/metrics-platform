{#
  core_metrics: one signed row per money movement (ADR-0008), in the original currency and in EUR.
  event_date is the date of the movement; a chargeback's is its card payment's date.
  Dimensions come from the whole base dimension tables; the payment method comes from the payment,
  which can be on another day, so payments are read unfiltered (`.render()`).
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

with events as (
    -- columns: event_date, event_type, event_id, account_id, subscription_id (invoice lines),
    -- payment_key (to find the payment), currency, amount (signed), counts_in_net_revenue
    select
        event_date, 'invoice_line' as event_type, 'invoice_line:' || invoice_line_id as event_id,
        account_id, subscription_id, 'invoice:' || invoice_id as payment_key,
        currency, amount, true as counts_in_net_revenue
    from {{ ref('base_invoice_lines') }}

    union all
    select
        event_date, 'discount', 'discount:' || invoice_line_id,
        account_id, subscription_id, 'invoice:' || invoice_id,
        currency, -discount_amount, true
    from {{ ref('base_invoice_lines') }}
    where discount_amount > 0

    union all
    select
        event_date, 'purchase', 'purchase:' || purchase_id,
        account_id, null, 'purchase:' || purchase_id,
        currency, amount, true
    from {{ ref('base_purchases') }}

    union all
    select
        event_date, 'refund', 'refund:' || refund_id,
        account_id, null, source_type || ':' || source_id,
        currency, -amount, true
    from {{ ref('base_refunds') }}

    union all
    select
        event_date, 'credit', 'credit:' || credit_id,
        account_id, null, null,
        currency, -amount, true
    from {{ ref('base_credits') }}

    union all
    select
        event_date, 'chargeback_lost', 'chargeback_lost:' || chargeback_id,
        account_id, null, payment_id,
        currency, -amount, true
    from {{ ref('base_chargebacks') }}
    where status = 'lost'

    union all
    select
        event_date, 'chargeback_won', 'chargeback_won:' || chargeback_id,
        account_id, null, payment_id,
        currency, 0, false
    from {{ ref('base_chargebacks') }}
    where status = 'won'

    union all
    select
        event_date, 'chargeback_fee', 'chargeback_fee:' || chargeback_id,
        account_id, null, payment_id,
        currency, -fee, false
    from {{ ref('base_chargebacks') }}
    where status = 'opened'

    union all
    select
        event_date, 'card_payment', 'card_payment:' || payment_id,
        account_id, null, payment_id,
        currency, amount, false
    from {{ ref('base_payments') }}
    where method = 'card'

    union all
    select
        event_date, 'chargeback_opened', 'chargeback_opened:' || chargeback_id,
        account_id, null, payment_id,
        currency, 0, false
    from {{ ref('base_chargebacks') }}
    where status = 'opened'
),

-- a payment is found by its id (chargebacks, card payments) or by what it paid (invoice, purchase)
payments as (
    select payment_id as payment_key, method from {{ ref('base_payments').render() }}
    union all
    select source_type || ':' || source_id, method from {{ ref('base_payments').render() }}
),

-- events that aren't invoice lines: the account's subscription active on the event date
active_subscription as (
    select e.event_id, s.plan_id
    from events as e
    inner join {{ ref('base_subscriptions') }} as s
        on s.account_id = e.account_id
        and e.event_date >= s.started_date
        and (s.cancelled_date is null or e.event_date <= s.cancelled_date)
    where e.subscription_id is null
    qualify row_number() over (partition by e.event_id order by s.started_date desc, s.subscription_id) = 1
)

select
    e.event_date,
    e.event_type,
    e.event_id,
    e.account_id,
    o.parent_org_id,
    a.org_id,
    o.name as org_name,
    a.country_code,
    c.region,
    coalesce(p.plan_tier, 'none') as plan_tier,
    coalesce(p.billing_interval, 'none') as billing_interval,
    coalesce(pay.method, a.payment_method) as payment_method,
    e.currency,
    e.amount,
    f.eur_per_unit,
    round(e.amount * f.eur_per_unit, 2)::decimal(18, 2) as amount_eur,
    e.counts_in_net_revenue
from events as e
left join {{ ref('base_accounts') }} as a on a.account_id = e.account_id
left join {{ ref('base_organizations') }} as o on o.org_id = a.org_id
left join {{ ref('base_countries') }} as c on c.country_code = a.country_code
left join {{ ref('base_subscriptions') }} as s on s.subscription_id = e.subscription_id
left join active_subscription as act on act.event_id = e.event_id
left join {{ ref('base_plans') }} as p on p.plan_id = coalesce(s.plan_id, act.plan_id)
left join payments as pay on pay.payment_key = e.payment_key
left join {{ ref('base_fx_rates') }} as f on f.event_date = e.event_date and f.currency = e.currency

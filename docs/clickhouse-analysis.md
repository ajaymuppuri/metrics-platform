# Example analyses in ClickHouse

Six questions answered in ClickHouse SQL on the two copied revenue tables, `core_metrics.revenue_events` (one signed row per money movement) and `core_metrics.daily_revenue` (the daily rollup by business unit, country, plan tier, billing interval, payment method and currency). Copy the data first (`make run`, then `make ch-load`), then paste a query into http://localhost:8123/play or `make ch-client`. Every query is run against ClickHouse by `tests/test_clickhouse_sink.py`.

Definitions used below (ADR-0008, `dbt/models/core_metrics/`):

- **Net revenue (NR)** = gross billed + purchases - discounts - credits - refunds - lost chargebacks. In `daily_revenue` every amount is stored positive and subtracted by the query; in `revenue_events` the amount is signed and `counts_in_net_revenue` marks the rows that belong in NR, so NR is `sumIf(amount_eur, counts_in_net_revenue)`.
- A **business unit** is an organisation (`org_id`, `org_name`). "Org A" is `org_id = 'org_a'`, named Acme Europe GmbH.
- `_eur` columns are converted at the day's FX rate; `_local` columns are in the unit's currency (`currency`).

Name a result column differently from the table column it sums (`gross_eur`, not `gross_billed_eur`): ClickHouse reads a repeated name as the alias and rejects an aggregate inside an aggregate.

Amounts are `Decimal(18, 2)`. Dividing one decimal by another fails on a zero, so the ratios below convert with `toFloat64` and use `nullIf(..., 0)`.

## 1. Net revenue for Org A in Germany, by month

```sql
SELECT
    toStartOfMonth(event_date) AS month,
    sum(gross_billed_eur + purchases_eur - discounts_eur - credits_eur
        - refunds_eur - lost_chargebacks_eur) AS net_revenue_eur
FROM core_metrics.daily_revenue
WHERE org_id = 'org_a' AND country_code = 'DE'
GROUP BY month
ORDER BY month;
```

One row per month with NR in EUR for accounts in Germany that Org A serves. It's the same number as the `net_revenue` metric filtered the same way in the Metrics API and Claude.

## 2. Net revenue by business unit and region, by month, in EUR and in local currency

```sql
SELECT
    toStartOfMonth(event_date) AS month,
    org_name,
    region,
    currency,
    sum(gross_billed_eur + purchases_eur - discounts_eur - credits_eur
        - refunds_eur - lost_chargebacks_eur) AS net_revenue_eur,
    sum(gross_billed_local + purchases_local - discounts_local - credits_local
        - refunds_local - lost_chargebacks_local) AS net_revenue_local
FROM core_metrics.daily_revenue
GROUP BY month, org_name, region, currency
ORDER BY month, org_name, region;
```

`net_revenue_local` is in `currency`, so only compare it across rows with the same currency. For a unit that bills in EUR the two columns match.

## 3. FX effect: each unit's net revenue in local currency vs EUR

```sql
SELECT
    toStartOfMonth(event_date) AS month,
    org_name,
    currency,
    sum(gross_billed_local + purchases_local - discounts_local - credits_local
        - refunds_local - lost_chargebacks_local) AS net_revenue_local,
    sum(gross_billed_eur + purchases_eur - discounts_eur - credits_eur
        - refunds_eur - lost_chargebacks_eur) AS net_revenue_eur,
    round(toFloat64(net_revenue_eur) / nullIf(toFloat64(net_revenue_local), 0), 6)
        AS effective_eur_per_unit
FROM core_metrics.daily_revenue
GROUP BY month, org_name, currency
ORDER BY org_name, currency, month;
```

`effective_eur_per_unit` is the average rate the month's revenue was converted at (EUR per unit of local currency; 1 for EUR units, empty when local NR is 0). When it moves from one month to the next for the same unit, the change in EUR NR is partly FX and not only business.

## 4. Chargeback rate by country and payment method

```sql
SELECT
    country_code,
    payment_method,
    sum(card_payments) AS card_payments_n,
    sum(chargebacks_opened) AS opened_n,
    sum(chargebacks_won) AS won_n,
    sum(chargebacks_lost) AS lost_n,
    opened_n - won_n - lost_n AS open_n,
    round(opened_n / nullIf(card_payments_n, 0), 4) AS chargeback_rate,
    sum(lost_chargebacks_eur) AS lost_eur
FROM core_metrics.daily_revenue
GROUP BY country_code, payment_method
HAVING opened_n > 0 OR card_payments_n > 0
ORDER BY chargeback_rate DESC, country_code, payment_method;
```

`chargeback_rate` is disputes opened per card payment, counted on the payment's date (that's the date a chargeback is filed under). Only card payments can be disputed, so other payment methods show no rate; they'd appear only if they had chargebacks.

`open_n` is the disputes still undecided: opened, minus won, minus lost. A won chargeback moves no money, so it has a zero-amount `chargeback_won` row in `revenue_events` and a `chargebacks_won` count in `daily_revenue`; only lost ones reduce NR.

## 5. Top 10 accounts by net revenue, with their unit and country

```sql
SELECT
    account_id,
    org_name,
    country_code,
    sumIf(amount_eur, counts_in_net_revenue) AS net_revenue_eur
FROM core_metrics.revenue_events
GROUP BY account_id, org_name, country_code
ORDER BY net_revenue_eur DESC, account_id
LIMIT 10;
```

The ten accounts with the highest NR over everything copied. Add `WHERE event_date >= '2026-11-01'` for a period. An account that appears twice would have changed country or unit; the grouping keeps those rows apart.

## 6. Discount share of gross billed, by plan tier

```sql
SELECT
    plan_tier,
    sum(gross_billed_eur) AS gross_eur,
    sum(discounts_eur) AS discount_eur,
    round(toFloat64(discount_eur) / nullIf(toFloat64(gross_eur), 0), 4) AS discount_share
FROM core_metrics.daily_revenue
GROUP BY plan_tier
HAVING gross_eur > 0
ORDER BY plan_tier;
```

`discount_share` is the part of the list price given away as discounts (0.10 means 10%). Purchases and credits have no invoice line, so they take the account's active subscription tier on their date; `none` means the account had no active subscription then. The `HAVING` drops tiers with no invoice lines (gross billed 0), such as `none`.

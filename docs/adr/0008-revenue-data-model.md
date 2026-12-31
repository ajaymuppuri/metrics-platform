# ADR-0008: Revenue data model: a parent group, three currencies, event-level revenue

Status: Accepted (2026-12-15)

## Context
The first design (DESIGN.md §3, ADR-0001, ADR-0004) describes one EUR-only entity with a single rollup. That is too simple to answer the questions the platform is for, such as *"What was net revenue (NR) for Org A in Germany last month?"*, with the same number in ClickHouse SQL, the Metrics API and Claude through MCP. Epic #25 replaces the spike data with a multi-entity, multi-currency business. This record fixes the data model that the generator, the raw loader, `base`, `core_metrics`, the metrics and the ClickHouse copy all share.

## Decision

### Organisations
One parent, **Acme Group**, reports in EUR. Business units are independent billing entities; their revenue rolls up to the parent.

| Org | Name | Entity country | Billing currency |
|---|---|---|---|
| Parent | Acme Group | none | EUR (reporting currency) |
| Org A | Acme Europe GmbH | DE | EUR |
| Org B | Acme Americas Inc. | US | USD |
| Org C | Acme India Pvt. Ltd. | IN | INR |

The hierarchy is **one level** below the parent (`parent_org_id`). Deeper nesting is out of scope.

### Geography
The dimension is the customer's **billing country**, rolled up to a region:

| Region | Countries |
|---|---|
| DACH | DE, AT, CH |
| Western Europe | FR, NL, GB |
| Southern Europe | ES, IT |
| North America | US, CA |
| APAC | IN, SG |

An account is served by the unit of its region (DACH and Europe by Org A, North America by Org B, APAC by Org C), with about **10% cross-border**: served by another unit. So "Org A in Germany" and "Org A in France" both exist, and so does "Org B in Germany".

### Currencies
Amounts are in the **billing unit's currency** (EUR, USD or INR). A synthetic, seeded, daily `fx_rates` table (EUR per one unit of USD and INR; EUR is 1) converts every amount to EUR **at the rate of its own event date**: an invoice at its invoice date, a refund at its refund date, a chargeback at the date of its original card payment. Rows keep the original amount and currency next to the EUR amount. Rates are synthetic because the platform is fully local; real rates from an external source are out of scope.

### Source tables (the landing contract)
The generator, the raw loader and `base` share these columns.

| Table | Columns | Delivered |
|---|---|---|
| `organizations` | org_id, name, parent_org_id, entity_country, currency | whole table |
| `countries` | country_code, name, region | whole table |
| `plans` | plan_id, plan_tier, billing_interval, currency, list_price | whole table |
| `fx_rates` | rate_date, currency, eur_per_unit | daily, by `rate_date` |
| `accounts` | account_id, org_id, country_code, company_name, payment_method, created_date | daily changes, by `created_date` |
| `subscriptions` | subscription_id, account_id, plan_id, started_date, cancelled_date, changed_date | daily changes, by `changed_date` |
| `invoice_lines` | invoice_line_id, invoice_id, subscription_id, account_id, invoice_date, currency, amount, discount_amount | daily, by `invoice_date` |
| `purchases` | purchase_id, account_id, purchase_date, product, currency, amount | daily |
| `payments` | payment_id, account_id, payment_date, source_type (invoice / purchase), source_id, method (card / sepa / bank_transfer), currency, amount | daily |
| `refunds` | refund_id, account_id, refund_date, source_type, source_id, currency, amount | daily; some late (up to 14 days) |
| `credits` | credit_id, account_id, credit_date, currency, amount, reason | daily; some late (up to 7 days) |
| `chargebacks` | chargeback_id, payment_id, account_id, payment_date, status_date, status (opened / won / lost), currency, amount, fee | one row per status change, filed under the original payment's date (`payment_date` is the event date and the landing folder); the row arrives on its `status_date`: opened 7 to 56 days after the card payment, resolved 14 to 42 days later |

### Landing layout
Event and change tables keep the current contract, `data/landing/<table>/event_date=YYYY-MM-DD/batch-NNNN.csv`; the folder date is the table's date column (the "by" column above). Whole tables land as `data/landing/<table>/full/batch-NNNN.csv`, and the **latest batch is the table**. Landing files are never edited in place: a delivery is a new batch file, an undo deletes the batch.

**Amendment (2026-12-16, #51):** every daily table gets a file for every delivered day, header-only if it has no rows that day; a day without a file never gets a `raw` partition, so it never builds.

### Metrics
- **Net revenue** = gross billed + purchases − discounts − credits − refunds − lost chargebacks. A lost chargeback reduces NR on the date of the original payment.
- **Chargeback fees** are a separate metric, on the date of the original payment (not the day the chargeback opens).
- Open and won chargebacks do not reduce NR. A won one is a zero-amount `chargeback_won` row in `revenue_events` and a `chargebacks_won` count in `daily_revenue`, so open / won / lost can be split (open = opened − won − lost).
- **Chargeback rate**, per payment day = disputes (one per `chargeback_id`, whatever the latest status) on card payments made that day / card payments that day. Recent days rise as disputes open, up to 56 days later.
- Metrics: `gross_billed_revenue`, `purchases_revenue`, `discounts`, `credits`, `refunds`, `lost_chargebacks`, `chargeback_fees`, `net_revenue` (synonyms "NR", "net revenue"), `chargeback_rate`.
- Revenue stays on the event date (no recognition over service periods, as in ADR-0001).

### `core_metrics` holds two tables
- `core_metrics.revenue_events`: one signed row per money movement (invoice line, discount, purchase, refund, credit, lost chargeback, chargeback fee), with the amount in the original currency and in EUR, and every dimension joined in. The event-level table for analysis.
- `core_metrics.daily_revenue`: the daily rollup by parent org, business unit, country, region, plan tier, billing interval, payment method and currency. MetricFlow sits on it.

Only `fx_rates` and the money tables (`invoice_lines`, `purchases`, `payments`, `refunds`, `credits`, `chargebacks`) are microbatch in `base`. `accounts` and `subscriptions` are plain tables (latest state per id), like `organizations`, `countries` and `plans`: microbatch filtering would leave `revenue_events` for day D with only the accounts and subscriptions changed on D, losing the dimensions. A dimension change does not restate past days; it applies from the next build of a day.

**Rebuild rule for plain base tables:** a plain `base` dimension table (`accounts`, `subscriptions`, `organizations`, `countries`, `plans`) rebuilds whenever any day of its raw source changes, and the `core_metrics` days affected run after it, in a later automation evaluation (Dagster can't put an unpartitioned and a daily asset in one run; owner's decision of 2026-12-16). Otherwise `make drop` landing day D with new accounts would reload `raw.accounts` but leave `base.accounts` stale, and `core_metrics.revenue_events` for day D would join the old table. Today only microbatch models get an automation condition, so #31 adds this one.

Both `core_metrics` tables are daily (microbatch) tables, so the ClickHouse sink (ADR-0007) copies both, each with a DDL file. `base` is not copied.

### Volume and determinism
Default: **500 accounts, 180 days ending today, seed 42** (since [ADR-0016](0016-history-of-a-running-business.md): 1,000 accounts from 1 July 2026). Output is reproducible, and a drop of day D writes exactly what a full generation up to D with the same history start would have produced for D. Tests use a small hand-written fixture with hand-worked expected values, not the default volume.

### `make run`
`make run` rebuilds from scratch by default: it wipes landing, the lake, ClickHouse's `core_metrics` database and Dagster's run history, then generates fresh data and builds it. `make run FRESH=0` keeps the current data.

## Alternatives considered
- **Real FX rates from an external source:** realistic, but a remote call at runtime breaks the "fully local" rule. A seeded table is reproducible.
- **Converting at one rate (month end or today):** simpler, but a day's EUR amount would change whenever the rate changed, which breaks day-level rebuilds. Conversion at the event date keeps a day's numbers a function of that day's rows and that day's rate.
- **Ratable revenue recognition:** still rejected (ADR-0001): one invoice would touch many partitions.
- **Semantic models on `revenue_events`:** maximally sliceable, but slower and ungoverned; the rollup stays the metrics source (ADR-0004).
- **Several organisation levels:** more realistic, more joins; one level proves the roll-up.

## Consequences
- Every sub-issue of epic #25 builds on the tables and columns above; changing them needs a change to this record.
- Chargeback rows (openings and resolutions) are filed under the original payment's date, so late refunds, credits and chargeback status changes all land in earlier days and those days rebuild in the lake and in ClickHouse. A dispute lost weeks later restates the payment day's NR.
- A payment can be both refunded and disputed; if the chargeback is lost, NR subtracts the money twice. The generator does not prevent it. **Decision (owner, 2026-12-16): this is intended.** The merchant really pays out twice (the refund, and the chargeback debit), so net revenue follows the literal formula with no cap: a refund and a lost chargeback of the same payment each subtract the full amount, each on its own event date (the refund on `refund_date`, the chargeback on the payment date). `tests/test_core_metrics.py` pins it.
- `invoice_lines` carry no `plan_id`, so plan tier comes from the latest subscription: a late rebuild of an old day re-slices it by the current plan until `make run` rebuilds from scratch.
- `fx_rates` is a daily table: a late or changed rate rebuilds that day's EUR amounts.
- NR in ClickHouse SQL over `revenue_events` and through MetricFlow over `daily_revenue` must agree; a golden test pins it on the fixture.
- The spike tables, metric and examples are retired (last sub-issue of the epic).

Note: filing chargebacks under the payment date was the owner's decision on 2026-12-15, overriding the original wording of #29 (folder = status date).

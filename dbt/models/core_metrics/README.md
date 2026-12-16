# core_metrics

The metrics layer: daily rollups that metric definitions sit on. Reads `base` only, with one exception: `daily_revenue` reads `revenue_events` (below).

What happens between `base` and `core_metrics`:
- **Business logic**: joins between base tables and rules such as net revenue = gross + purchases − discounts − credits − refunds − lost chargebacks are defined here, once.
- **Aggregation**: one row per day and per dimension the metrics can be sliced by.
- **Metric definitions**: MetricFlow semantic models and metrics live next to these tables (`_daily_revenue.yml`, `_spike.yml`).

This layer is the source of truth for numbers: the Metrics API, Claude and ClickHouse read it.

Today: `core_metrics.revenue_events` and `core_metrics.daily_revenue` (ADR-0008), `core_metrics.spike_daily_revenue` (metric `spike_revenue`, until #36) and `core_metrics.metricflow_time_spine`.

## Revenue tables

Both are microbatch on `event_date` (see Configuration) and carry `config: event_time: event_date` in `_revenue.yml`.

### `revenue_events`: one signed row per money movement

Amounts are in the event's currency and in EUR: `amount_eur = round(amount * eur_per_unit, 2)`, with `base.fx_rates` joined on (`event_date`, `currency`), the rate of the event's own day. A missing rate leaves `eur_per_unit` NULL and the `not_null` tests on `eur_per_unit` and `amount_eur` fail the build; nothing is silently dropped.

| `event_type` | From | `event_date` | Signed `amount` | `counts_in_net_revenue` |
|---|---|---|---|---|
| `invoice_line` | `invoice_lines` | invoice date | + amount (before discount) | yes |
| `discount` | `invoice_lines` with `discount_amount > 0` | invoice date | − discount | yes |
| `purchase` | `purchases` | purchase date | + amount | yes |
| `refund` | `refunds` | refund date | − amount | yes |
| `credit` | `credits` | credit date | − amount | yes |
| `chargeback_lost` | `chargebacks`, status `lost` | payment date | − amount (also when the payment was refunded: it subtracts twice, ADR-0008) | yes |
| `chargeback_fee` | `chargebacks`, status `opened` | payment date | − fee | no |
| `card_payment` | `payments`, method `card` | payment date | + amount | no (chargeback rate) |
| `chargeback_opened` | `chargebacks`, status `opened` | payment date | 0 | no (chargeback rate) |
| `chargeback_won` | `chargebacks`, status `won` | payment date | 0 (a won dispute moves no money) | no (counted as `chargebacks_won`) |

Chargeback rows are filed under the original card payment's date, so a lost chargeback and its fee count on that day at that day's rate, whenever the status changed.

Columns: `event_date, event_type, event_id` (`<event_type>:<source id>`, unique), `account_id, parent_org_id, org_id, org_name, country_code, region, plan_tier, billing_interval, payment_method, currency, amount, eur_per_unit, amount_eur, counts_in_net_revenue`.

Dimensions come from the whole `base` tables (accounts, organizations, countries, subscriptions, plans, payments), not the day's slice:
- **Plan tier and interval:** an invoice line's subscription; for every other event the account's subscription active on the event date (started on or before it, not cancelled before it; the latest start if several), `none` if there is none.
- **Payment method:** the payment of the invoice or purchase an event belongs to (a refund: the payment of what it refunds; a chargeback or card payment: its own payment), otherwise the account's method (credits). Payments are read unfiltered with `ref('base_payments').render()`, because the payment can be on another day than the event.
- **Unit and country:** the account's `org_id` and `country_code` (a cross-border account is served by another unit than its region's).

**Net revenue** = the sum of `amount_eur` where `counts_in_net_revenue` = gross + purchases − discounts − credits − refunds − lost chargebacks. There is no cap: a card payment that is both refunded and lost in a chargeback subtracts twice, as intended (the merchant pays out twice; ADR-0008).

### `daily_revenue`: the rollup MetricFlow sits on

Grain: `event_date × parent_org_id × org_id × country_code × region × plan_tier × billing_interval × payment_method × currency`. `org_name` is carried along (one name per `org_id`, so it does not change the grain). All amounts are positive (the metric subtracts): `gross_billed`, `purchases`, `discounts`, `credits`, `refunds`, `lost_chargebacks`, `chargeback_fees`, each as `*_eur` and `*_local` (the grain has one currency per row), plus the counts `invoice_lines, purchases, card_payments, chargebacks_opened, chargebacks_lost, chargebacks_won`.

**The one exception to "reads `base` only":** `daily_revenue` does `ref('core_metrics_revenue_events')`. It is a rollup of the event table, so the two cannot disagree: `tests/test_core_metrics.py` pins that they reconcile per day and currency, and with `base`.

## Configuration

### Folder settings

| Setting | Value | What it does |
|---|---|---|
| `+schema` (in `dbt_project.yml`) | `core_metrics` | Every model in this folder is created in the `core_metrics` schema. Table names drop the `core_metrics_` file prefix (`generate_alias_name` macro, see `dbt/README.md`). |

### Model `config(...)`: rebuild one day at a time

Every event table in this layer uses the same block:

```sql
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
```

| Setting | Value | What it does | Why |
|---|---|---|---|
| `materialized` | `incremental` | The table is built once, then updated on later runs instead of being dropped and recreated. | Rebuilding only the days that changed. Overrides the project default `+materialized: table`. |
| `incremental_strategy` | `microbatch` | Updates happen in time slices (batches). For each batch dbt deletes that slice's rows, then inserts the recomputed ones. A day whose input rows are all gone ends up empty. | This is the partition contract (DESIGN.md §5): Dagster rebuilds a day with `--event-time-start <day> --event-time-end <day + 1>`, and `dbt retry` reruns only failed days. |
| `event_time` | `event_date` | The column that says which day a row belongs to. dbt uses it to choose the rows to delete, and to read only that day from inputs that also declare `event_time`. | Keeps a one-day rebuild from scanning or touching other days. |
| `batch_size` | `day` | One batch = one day. | Matches Dagster's daily partitions: one Dagster partition is one dbt batch. |
| `begin` | `var('lake_start_date')` | The first day built on a first run or `--full-refresh`; dbt creates one batch per day from here to today. | One start date for every model, set in `dbt_project.yml` (`2026-11-01`). |
| `lookback` | `0` | How many earlier days an ordinary run also rebuilds (dbt's default is 1). | Dagster names exactly which days to rebuild, late data included. **Consequence:** a plain `make dbt` on an existing lake rebuilds only today. To pick up changes to past days, use `make dbt ARGS="build --full-refresh"` or pass `--event-time-start/--event-time-end`. |
| `partitioned_by` | `['event_date']` | DuckLake storage layout (dbt-duckdb option): each day's rows are written to their own folder, `data/lake/<layer>/<table>/event_date=YYYY-MM-DD/`. | Aligned with `event_time`, so rebuilding a day touches exactly one folder. Microbatch decides *what* is rebuilt; `partitioned_by` decides *where* it is stored. |

The model's YAML repeats `config: event_time: event_date` so that models reading this one can also filter to the batch's day.

### Tests in the YAML

| Test | On | What it checks |
|---|---|---|
| `not_null` | `spike_daily_revenue.event_date` | Every row belongs to a day. |
| `unique`, `not_null` | `revenue_events.event_id` | One row per event. |
| `not_null` | every dimension of `revenue_events` and `daily_revenue`, `eur_per_unit`, `amount_eur` | A join that found nothing (an account, org, country, plan or **FX rate**) fails the build instead of producing NULL. Hard errors here, unlike the `warn` relationships in `base`. |
| `accepted_values` | `revenue_events.event_type`, `plan_tier` (also `none`), `billing_interval` (also `none`), `currency` | Only the known values reach the metrics layer. |
| `accepted_values` | `spike_daily_revenue.plan_tier` | Only `starter`, `pro`, `enterprise` reach the metrics layer. |

`accepted_values` takes its list under `arguments: values:` (the dbt 1.11+ form for generic test arguments). Tests run with `make dbt` (`build` runs models and their tests) and fail the build on bad data.

### Time spine (`core_metrics_metricflow_time_spine`)

A calendar: one row per day from a year before `lake_start_date` to three years after it. MetricFlow needs it to show days with no data, roll days up to weeks and months, and compute running totals and period comparisons.

| Setting | Where | Value | What it does |
|---|---|---|---|
| `materialized` | `.sql` | `table` | Rebuilt whole on every run. It's small and isn't event data, so it isn't microbatched or partitioned. |
| `time_spine` | `_time_spine.yml` | (block) | Registers this model as MetricFlow's time spine. Without one, `mf validate-configs` and `mf query` fail. |
| `standard_granularity_column` | `_time_spine.yml` | `date_day` | The column with one row per day. |
| `granularity` | `_time_spine.yml`, on `date_day` | `day` | Declares the column's grain. |

It is not copied to ClickHouse.

### Revenue semantic model and metrics (`_daily_revenue.yml`)

One semantic model on `core_metrics_daily_revenue`, primary entity `revenue` (dimensions read `revenue__org_id`, `revenue__country_code`, …), time dimension `event_date` (→ `metric_time`). Categorical dimensions: `parent_org_id`, `org_id`, `org_name`, `country_code`, `region`, `plan_tier`, `billing_interval`, `payment_method`, `currency`. Measures: a `sum` of every `*_eur` column and of each count. Every metric carries the governance `meta` (owner, `certified: true`, synonyms, `currency: EUR`, `revenue_timing: event_date`).

| Metric | Type | Definition |
|---|---|---|
| `gross_billed_revenue`, `purchases_revenue`, `discounts`, `credits`, `refunds`, `lost_chargebacks`, `chargeback_fees` | simple | the sum of the matching `*_eur` measure (positive) |
| `card_payments`, `chargebacks_opened` | simple | counts; the inputs of `chargeback_rate` (a ratio needs metrics, not measures) |
| `net_revenue` (synonyms NR, NR revenue, net revenue) | derived | `gross_billed_revenue + purchases_revenue - discounts - credits - refunds - lost_chargebacks`; fees are not in it |
| `chargeback_rate` | ratio | `chargebacks_opened / card_payments`, per payment day (ADR-0008) |

Golden values on the revenue fixture (`tests/test_core_metrics.py`): NR for `org_a` in `DE` over 2026-11-01..03 is 4,550.20; all units and countries together 4,633.89; `chargeback_rate` 2/6.

### Spike semantic model and metric (`_spike.yml`)

MetricFlow's definitions sit next to the tables they describe.

| Key | Value | What it does |
|---|---|---|
| `semantic_models[].model` | `ref('core_metrics_spike_daily_revenue')` | The table this semantic model reads. |
| `primary_entity` | `spike_revenue_row` | Names the thing each row describes. Needed because the model declares no join keys (`entities`); dimensions are then addressed as `spike_revenue_row__plan_tier`. |
| `defaults.agg_time_dimension` | `event_date` | The time column measures are aggregated over. It becomes `metric_time` in queries (`--group-by metric_time__day`). |
| `dimensions` (`type: time`) | `event_date`, `time_granularity: day` | A time dimension at day grain. |
| `dimensions` (`type: categorical`) | `plan_tier` | A dimension metrics can be grouped or filtered by. |
| `measures` | `revenue_eur`, `agg: sum` | The aggregation MetricFlow applies. With no `expr`, it reads the column of the same name. |
| `metrics[].type` | `simple` | A metric that is exactly one measure. |
| `metrics[].type_params.measure` | `revenue_eur` | The measure behind `spike_revenue`. |
| `metrics[].label`, `description` | text | Shown to people and to the Metrics API / Claude. |
| `metrics[].config.meta` | `owner`, `certified`, `synonyms`, `currency`, `revenue_timing` | Governance fields (DESIGN.md §6). The Metrics API publishes them; `synonyms` let `/metrics?search=` (and Claude) find a metric by the names people use. |

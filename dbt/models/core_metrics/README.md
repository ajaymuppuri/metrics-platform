# core_metrics

The metrics layer: daily rollups (and the whole tables `experiment_visitors`, `product_changes` and `subscription_days`) that metric definitions sit on. Reads `base` only, with one exception: `daily_revenue` reads `revenue_events` (below).

What happens between `base` and `core_metrics`:
- **Business logic**: joins between base tables and rules such as net revenue = gross + purchases − discounts − credits − refunds − lost chargebacks are defined here, once.
- **Aggregation**: one row per day and per dimension the metrics can be sliced by.
- **Metric definitions**: MetricFlow semantic models and metrics live next to these tables (`_daily_revenue.yml`, `_experiment_visitors.yml`, `_product.yml`, `_subscriptions.yml`).

This layer is the source of truth for numbers: the Metrics API, Claude and ClickHouse read it.

Today: `core_metrics.revenue_events` and `core_metrics.daily_revenue` (ADR-0008), `core_metrics.experiment_visitors` (ADR-0009), `core_metrics.product_events` and `core_metrics.product_changes` (ADR-0014), `core_metrics.subscription_days` (ADR-0015), and `core_metrics.metricflow_time_spine`.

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

## Experiment table

### `experiment_visitors`: one row per experiment and visitor (ADR-0009)

Built from `base.exposures` and `base.conversions` (the exp-assignments app's events). A **whole table** (`materialized='table'`, not microbatch): a visitor's first exposure and their 7-day window cross days, so one day's rows depend on other days. Every build reads both base tables in full and starts from scratch, so a rerun gives the same rows. Dagster gives it `REFRESH_WHOLE_TABLE`: it is rebuilt whole when any day of either base table changes, with no missing-day check. It isn't daily, so the ClickHouse sink doesn't copy it.

| Column | Rule |
|---|---|
| `experiment`, `visitor_id` | The grain: one row per pair with at least one exposure. Trials of visitors never exposed are ignored. |
| `variant` | The only variant the visitor saw; NULL if they saw more than one. |
| `excluded` | True if they saw more than one variant. |
| `first_exposure_time`, `first_exposure_date` | Their earliest exposure (UTC) and its day; the day is `metric_time`. |
| `converted` | A `trial_started` with `first_exposure_time <= event_time < first_exposure_time + interval 168 hours`, counted once. A trial in the same second counts; one before the exposure doesn't, but a later one inside the window does; one at exactly 168 hours doesn't. A visitor whose window hasn't closed yet counts as not converted so far (documented, not filtered). |
| `converted_time` | The earliest trial inside the window; NULL if not converted. |

Tests (`_experiment_visitors.yml`): `experiment || ':' || visitor_id` unique; `experiment`, `visitor_id`, `excluded`, `first_exposure_time`, `first_exposure_date`, `converted` not null; `(variant is null) = excluded` and `(converted_time is not null) = converted` always true (`accepted_values` on the expression).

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

### Owning team (`config: group:`)

Set in the model's YAML: `finance` for `revenue_events` and `daily_revenue`, `growth` for `experiment_visitors`, `product` for `product_events` and `product_changes`, `sales` for `subscription_days`. The time spine has none. The teams are the dbt groups in `models/_teams.yml` (ADR-0010).

### Tests in the YAML

| Test | On | What it checks |
|---|---|---|
| `not_null` | `revenue_events.event_date`, `daily_revenue.event_date` | Every row belongs to a day. |
| `unique`, `not_null` | `revenue_events.event_id` | One row per event. |
| `not_null` | every dimension of `revenue_events` and `daily_revenue`, `eur_per_unit`, `amount_eur` | A join that found nothing (an account, org, country, plan or **FX rate**) fails the build instead of producing NULL. Hard errors here, unlike the `warn` relationships in `base`. |
| `not_null` | every column of `product_events`, `product_changes` and `subscription_days` | As above; an unknown account or unit fails the build here. |
| `unique` | `product_events.event_id`, `product_changes.change_id` | One row per event and per release. |
| `unique` | `subscription_days`: day and `subscription_id` | One row per subscription and day. |
| `accepted_values` | `revenue_events.event_type`, `plan_tier` (also `none`), `billing_interval` (also `none`), `currency` | Only the known values reach the metrics layer. |

Every column of `revenue_events`, `daily_revenue`, `experiment_visitors`, `product_events`, `product_changes` and `subscription_days` is declared with a `description`; `tests/test_dbt_ducklake.py` compares them with the built tables.

`accepted_values` takes its list under `arguments: values:` (the dbt 1.11+ form for generic test arguments). Tests run with `make dbt` (`build` runs models and their tests) and fail the build on bad data.

`net_revenue_matches_raw` (on `revenue_events` and `daily_revenue`) calculates net revenue a second time, straight from `raw`, and fails if a day, country or plan tier differs by a cent (ADR-0012). It is the one thing here that reads `raw`: it checks this layer, no table is built from it. **A changed rule for net revenue changes it too**, by hand. A plain `make dbt` rebuilds only today, so after a changed `raw` it can fail for the older days that weren't rebuilt. It also fails there once an account's country or plan has changed, as past days keep the old one until they are rebuilt (ADR-0008). `make lake` rebuilds every day.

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

### Experiment semantic model and metrics (`_experiment_visitors.yml`)

One semantic model on `core_metrics_experiment_visitors`. Its primary entity `experiment_visitor` is declared under `entities` with `expr: experiment || ':' || visitor_id` (the table has no single key column), so dimensions read `experiment_visitor__experiment` and `experiment_visitor__variant`. `defaults.agg_time_dimension` is `first_exposure_date` (→ `metric_time`). `excluded` is deliberately not a dimension: the measures leave excluded visitors out with `case` expressions, all `agg: sum`, so a variant with no conversions gets 0, not NULL.

| Measure | `expr` |
|---|---|
| `visitors` | `case when not excluded then 1 else 0 end` |
| `conversions` | `case when not excluded and converted then 1 else 0 end` |
| `excluded_visitors` | `case when excluded then 1 else 0 end` |

| Metric | Type | Definition |
|---|---|---|
| `experiment_visitors` | simple | `visitors` |
| `experiment_conversions` | simple | `conversions` |
| `experiment_conversion_rate` (synonyms conversion rate, trial rate, A/B test) | ratio | `experiment_conversions / experiment_visitors` |
| `experiment_excluded_visitors` | simple | `excluded_visitors` |

Meta: owner, `certified: true`, synonyms; no `currency` (counts and a rate) and no `revenue_timing`. Grouped by variant, the excluded visitors' NULL-variant row has 0 visitors and 0 conversions and an empty rate (0 / 0).

Golden values on the experiment fixture (`tests/test_experiments.py`): `control` 5 visitors, 3 conversions, rate 0.6; `try_it_free` 4, 3, 0.75; 1 excluded visitor.

### Product semantic model and metrics (`_product.yml`)

`product_events` has one row per page view or click and is microbatch on `event_date`, like the revenue tables. `product_changes` has one row per release and is a whole table (ADR-0014).

One semantic model on `core_metrics_product_events`, primary entity `product_event` (dimensions read `product_event__page`, `product_event__org_name`, …), time dimension `event_date` (→ `metric_time`). Categorical dimensions: `page`, `element`, and `org_id`, `org_name`, `country_code`, `region`, `plan_tier` with the same values as in the revenue model.

| Metric | Type | Definition |
|---|---|---|
| `product_page_views` | simple | rows with `event_type` page_view |
| `product_clicks` | simple | rows with `event_type` click |

Golden values on the revenue fixture (`tests/test_product.py`): 4 page views and 2 clicks.

### Subscription semantic model and ARR (`_subscriptions.yml`)

`subscription_days` has one row per subscription and day and is a whole table (ADR-0015). Its semantic model has the primary entity `subscription_day` and the dimensions `billing_interval`, `country_code`, `currency`, `org_id`, `org_name`, `parent_org_id`, `plan_tier` and `region`.

| Metric | Type | Definition |
|---|---|---|
| `annual_recurring_revenue` (synonym ARR) | simple | sum of `arr_eur` on the **last day** of the period (`non_additive_dimension`: `event_date`, `max`) |

It is the only level among the metrics: never add up its days or months. Golden values on the revenue fixture (`tests/test_subscriptions.py`): EUR 7,545.87 / 7,569.39 / 7,626.26 on 11-01 / 11-02 / 11-03, so 7,626.26 for November.

### How a semantic model is written (`_daily_revenue.yml`)

MetricFlow's definitions sit next to the tables they describe.

| Key | Value | What it does |
|---|---|---|
| `semantic_models[].model` | `ref('core_metrics_daily_revenue')` | The table this semantic model reads. |
| `primary_entity` | `revenue` | Names the thing each row describes. Needed because the model declares no join keys (`entities`); dimensions are then addressed as `revenue__plan_tier`. |
| `defaults.agg_time_dimension` | `event_date` | The time column measures are aggregated over. It becomes `metric_time` in queries (`--group-by metric_time__day`). |
| `dimensions` (`type: time`) | `event_date`, `time_granularity: day` | A time dimension at day grain. |
| `dimensions` (`type: categorical`) | `plan_tier`, `country_code`, … | A dimension metrics can be grouped or filtered by. |
| `measures` | `gross_billed_eur`, …, `agg: sum` | The aggregation MetricFlow applies. With no `expr`, it reads the column of the same name. |
| `metrics[].type` | `simple` | A metric that is exactly one measure. |
| `metrics[].type_params.measure` | `gross_billed_eur` | The measure behind `gross_billed_revenue`. |
| `metrics[].label`, `description` | text | Shown to people and to the Metrics API / Claude. |
| `metrics[].config.meta` | `owner`, `certified`, `synonyms`, `currency`, `revenue_timing` | Governance fields (DESIGN.md §6). `owner` is a team from `models/_teams.yml` (ADR-0010). The Metrics API publishes them; `synonyms` let `/metrics?search=` (and Claude) find a metric by the names people use. |

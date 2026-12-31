# base

Cleaned and typed, one row per real-world thing or event. Reads `raw` only.

What happens between `raw` and `base`:
- **Types**: text becomes numbers and dates (`'49.00'` → `49.00` as `decimal(18,2)`).
- **Names and values**: consistent column names; free text normalised (`'Pro'`, `' Starter'` → `pro`, `starter`).
- **Duplicates**: a row that arrived in more than one batch is kept once, from the latest batch.
- **Tests**: unique and non-empty keys, allowed values. Bad data is caught here, before it reaches a metric.

No joins, no aggregation, no business rules: those belong in `core_metrics`.

Today:
- **Whole tables** (plain `table`, no microbatch), latest state per id: `base.organizations`, `base.countries`, `base.plans` (the latest batch of each is the table) and `base.accounts`, `base.subscriptions` (built from every raw day; the latest batch wins, a subscription's latest `changed_date` first). A day of revenue needs the account or plan whenever it was created, so these can't be filtered to the day.
- **Daily tables** (microbatch on `event_date`, below): `base.fx_rates` (`event_date` = rate date), `base.invoice_lines`, `base.purchases`, `base.payments`, `base.refunds`, `base.credits` (`event_date` = the invoice, purchase, payment, refund or credit date) and `base.chargebacks` (one row per status change; `event_date` = the original **payment** date, `status_date` the day the status changed; ADR-0008).
- **Experiment events** (daily, microbatch on `event_date`; ADR-0009): `base.exposures` and `base.conversions`, from the exp-assignments app's files. One row per `event_id`; `event_date` is the UTC day of `event_time`. `event_time` is parsed with `strptime(event_time, '%Y-%m-%dT%H:%M:%SZ')` into a plain `timestamp` (UTC, no time zone). Text is trimmed; `event_name` is lower-cased. Days the app never wrote (and the generator didn't fill) stay unbuilt; see the raw README.
- **Product tables** (ADR-0014): `base.product_events` (daily, microbatch on `event_date`, the UTC day of `event_time`; an empty `element` becomes NULL) and `base.product_changes` (a whole table; an empty `org_id`, released to every unit, becomes NULL).

Every model trims text, lower-cases enums (tier, interval, method, status, source type) and upper-cases currency codes. Amounts are `decimal(18,2)` (a comma decimal, `49,00`, is read as `49.00`), FX rates `decimal(18,6)`. A row sent twice is kept once from the latest batch, by its id (`chargeback_id` and `status` together for chargebacks, `event_date` and currency for FX, `event_id` for exposures and conversions, where rows with the same id in the same batch are told apart by their values, so the pick is deterministic; two different rows with one `event_id` would be an app bug, and which one is kept is arbitrary).

## Configuration

### Folder settings

| Setting | Value | What it does |
|---|---|---|
| `+schema` (in `dbt_project.yml`) | `base` | Every model in this folder is created in the `base` schema. Table names drop the `base_` file prefix (`generate_alias_name` macro, see `dbt/README.md`). |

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

Whole tables have no `config(...)` block: the project default (`table`) applies, and they have no `event_time`.

### Rebuilding whole tables

Dagster rebuilds a whole table (`any_dep_updated`) when any day of its raw source changes, so a new account reaches `base.accounts` after a drop. Daily tables' `eager_any_day` **ignores updates of whole tables**: a new account must not rebuild every day (180 days of `core_metrics`). That's safe because the generator only adds accounts and subscriptions and never changes an existing one's unit or country. A change to *existing* rows of a whole table is not propagated by itself: it needs a full rebuild (`make lake`, or a backfill of the daily tables). A day does wait while a whole table it reads (or that table's raw source) has an update it hasn't rebuilt from yet or is in progress. **If a whole table's rebuild fails, the days that read it stay waiting until it is rebuilt**: re-run the table. DESIGN.md §7 has the details.

The model's YAML repeats `config: event_time: event_date` so that models reading this one can also filter to the batch's day.

### Tests in the YAML

| Test | On | What it checks |
|---|---|---|
| `unique`, `not_null` | the id (`event_id`, `account_id`, `invoice_line_id`, ...) | One row per entity or event: proves duplicates from repeated batches are removed. |
| `unique` on an expression | `chargeback_id \|\| '\|' \|\| status` on `chargebacks`; `event_date \|\| '\|' \|\| currency` on `fx_rates` | A key made of more than one column (the model-level test's `column_name` is the expression). |
| `relationships` | account → organization and country; subscription → account and plan; invoice line → subscription; payment, refund, credit, purchase → account; payment and refund `source_id` → invoice line or purchase (by `source_type`); chargeback → payment | Every reference points to a row that exists. References between whole tables stay errors, except subscription → account (`severity: warn`: whole tables rebuild in separate runs, so a subscription can build before its new account). **On the daily tables (invoice lines, purchases, payments, refunds, credits, chargebacks) they are `severity: warn`**: in Dagster day runs the order of different tables' runs isn't guaranteed (a payment day can build before its invoice line day), so a hard failure would fail runs that fix themselves on the next one. #32's joins keep hard checks. |
| `not_null` | `event_date` (and `event_time`, `visitor_id` on exposures and conversions; `experiment`, `variant` on exposures) | Every event belongs to a day (and a partition). |
| `accepted_values` on an expression | `event_time::date = event_date` on `exposures` and `conversions`, values `[true]` with `quote: false` | Every event sits in the folder of its own UTC day (the app files by the day of `event_time`, ADR-0009). There is no `dbt_utils`: the model-level test's `column_name` is the expression, as for `unique` above. |
| `accepted_values` | enums | After normalising: currency `EUR`, `USD`, `INR`; tier `starter`, `pro`, `enterprise`; interval `monthly`, `annual`; method `card`, `sepa`, `bank_transfer`; status `opened`, `won`, `lost`; source type `invoice`, `purchase`; region (the five of ADR-0008); event name `trial_started`. |

`accepted_values` takes its list under `arguments: values:` (the dbt 1.11+ form for generic test arguments). Tests run with `make dbt` (`build` runs models and their tests) and fail the build on bad data.

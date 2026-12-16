# presentation

Report-ready tables for people to read directly. Reads `core_metrics` only.

What happens between `core_metrics` and `presentation`:
- **Shape for reading**: pivots, running totals, period-over-period comparisons.
- **No new logic**: everything here can be recomputed from `core_metrics`, so it is never a source of truth.

Today:
- `presentation.daily_revenue`: one row per day and business unit (org, with its `org_name`) with net revenue (NR) and its components in EUR (`gross_billed_eur`, `purchases_eur`, `discounts_eur`, `credits_eur`, `refunds_eur`, `lost_chargebacks_eur`, `net_revenue_eur`) plus `chargeback_fees_eur` (not part of NR). It sums `core_metrics.daily_revenue` over country, plan, interval, method and currency; NR = gross + purchases - discounts - credits - refunds - lost chargebacks, the same formula as the `net_revenue` metric.
- `presentation.spike_daily_revenue`: one row per day with a column per plan tier.

## Configuration

### Folder settings

| Setting | Value | What it does |
|---|---|---|
| `+schema` (in `dbt_project.yml`) | `presentation` | Every model in this folder is created in the `presentation` schema. Table names drop the `presentation_` file prefix (`generate_alias_name` macro, see `dbt/README.md`). |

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

Presentation tables aren't a source of truth, but they are still rebuilt by day: a late refund for one day then refreshes only that day's report row, the same way it flows through every other layer.

### Tests in the YAML

| Test | On | What it checks |
|---|---|---|
| `unique`, `not_null` | `event_date` (`spike_daily_revenue`) | Exactly one report row per day. |
| `unique` | `event_date \|\| '\|' \|\| org_id` (`daily_revenue`) | Exactly one report row per day and org. |
| `not_null` | `event_date`, `org_id`, `org_name`, `net_revenue_eur` (`daily_revenue`) | No row without a day, org, org name or NR. |

`accepted_values` takes its list under `arguments: values:` (the dbt 1.11+ form for generic test arguments). Tests run with `make dbt` (`build` runs models and their tests) and fail the build on bad data.

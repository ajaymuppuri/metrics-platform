# core_metrics

The metrics layer: daily rollups that metric definitions sit on. Reads `base` only.

What happens between `base` and `core_metrics`:
- **Business logic**: joins between base tables and rules such as net revenue = gross − discounts − credits − refunds are defined here, once.
- **Aggregation**: one row per day and per dimension the metrics can be sliced by.
- **Metric definitions**: MetricFlow semantic models and metrics live next to these tables (`_spike.yml`).

This layer is the source of truth for numbers: the Metrics API, Claude and ClickHouse read it.

Today: `core_metrics.spike_daily_revenue` (metric `spike_revenue`) and `core_metrics.metricflow_time_spine`.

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

### Semantic model and metric (`_spike.yml`)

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

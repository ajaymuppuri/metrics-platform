# dbt project

Transforms the lake through four layers, one folder each. Every folder has a README explaining its transformation and every config it uses:

| Layer | Folder | Reads | Does |
|---|---|---|---|
| `raw` | [`models/raw/`](models/raw/README.md) (sources) | landing files, via the raw loader | Data as it arrived, never transformed by dbt |
| `base` | [`models/base/`](models/base/README.md) | `raw` | Typed, cleaned, deduplicated |
| `core_metrics` | [`models/core_metrics/`](models/core_metrics/README.md) | `base` | Daily rollups + MetricFlow metric definitions (the source of truth) |
| `presentation` | [`models/presentation/`](models/presentation/README.md) | `core_metrics` | Report-ready tables |

## Running it

Always through `make`, from the repo root:

```bash
make dbt                                   # dbt build (models + tests)
make dbt ARGS="build --full-refresh"       # rebuild every day
make dbt ARGS="build --event-time-start 2026-11-03 --event-time-end 2026-11-04"   # one day
make mf ARGS="query --metrics net_revenue --group-by metric_time__day"
make tables / make show T=base.invoice_lines / make sql Q="select ..."
```

Don't `cd dbt && dbt ...` by hand: the lake's catalog stores the absolute path of its data folder, and the Makefile always passes exactly that path (`METRICS_DATA_DIR`). It also sets `DBT_PROFILES_DIR` and runs dbt from this folder.

`raw` must be loaded before dbt can build anything: `make lake` does both.

## YAML files are sorted by name

Every `.yml` under `models/` is kept in one order by `scripts/sort_dbt_yaml.py`, so a new column, dimension or metric always has one place to go:

- Every list whose items have a `name` is sorted A to Z at every level: groups, models, sources and their tables, columns, semantic models, entities, dimensions, measures, metrics, and a derived metric's input metrics.
- The top-level sections come in the order `version`, `groups`, `sources`, `models`, `semantic_models`, `metrics`.
- `data_tests`, lists of values (`synonyms`, accepted `values`) and the keys inside an item keep their written order.
- A comment on the line above an item moves with the item. Blank lines between items stay where they are.

`make format` sorts the files; `make lint` (and so `make test`, CI and the pre-commit hook) fails on an unsorted one. Columns therefore don't follow the SQL's column order, and metrics don't follow the net revenue formula: a derived metric's `expr` is where the formula reads.

## Teams (`models/_teams.yml`)

The dbt `groups` in this file are the teams that can own something, dummies for now ([ADR-0010](../docs/adr/0010-team-owners.md)). It is the only list: Python builds its `Team` enum from it (`packages/metrics_api/teams.py`), and metrics-copilot reads it from dbt's manifest. To add a team, add it here. A metric names its team in `meta.owner`, a `core_metrics` or `presentation` model in `config: group:`. dbt refuses an unknown group on a model; `tests/test_teams.py` checks the metrics. `raw`, `base` and the time spine have no team.

## Project settings (`dbt_project.yml`)

| Setting | Value | What it does | Why |
|---|---|---|---|
| `name`, `version` | `metrics_platform`, `0.1.0` | The project's name and version. | The name is used in `models:` / `seeds:` config paths below. |
| `config-version` | `2` | The `dbt_project.yml` format version. | Required by dbt; 2 is current. |
| `profile` | `metrics_platform` | Which connection in `profiles.yml` to use. | |
| `model-paths`, `seed-paths`, `macro-paths`, `test-paths` | `models`, `seeds`, `macros`, `tests` | Where dbt looks for each kind of file. | dbt defaults, stated explicitly. |
| `target-path`, `clean-targets` | `target`; `target`, `dbt_packages`, `logs` | Build output folder, and what `dbt clean` deletes. | All git-ignored. |
| `vars.lake_start_date` | `"2026-11-01"` | The first day in the lake. | Every microbatch model's `begin`, and the time spine's range. One place to change it. |
| `flags.send_anonymous_usage_stats` | `false` | Turns off dbt's usage tracking. | Nothing in the platform makes remote calls. |
| `on-run-end` | `record_test_results(results)` | Runs at the end of every `dbt build` or `dbt test`, also after a failure. | Keeps the results of the data tests in the lake. |
| `models: +materialized` | `table` | Default for every model. | Event models override it with `incremental` (microbatch); see the layer READMEs. |
| `models: <layer>: +schema` | `base`, `core_metrics`, `presentation` | The folder decides the schema. | The schema is the layer. |

## Connection (`profiles.yml`)

| Setting | Value | What it does | Why |
|---|---|---|---|
| `type` | `duckdb` | Use the dbt-duckdb adapter. | |
| `path` | `":memory:"` | dbt's DuckDB session lives in memory, with no `.duckdb` file. | The lake is the only database; no file lock to collide with readers. |
| `database` | `lake` | Models are created in the attached lake, not the in-memory database. | |
| `schema` | `main` | Fallback schema for anything without a `+schema`. | Every folder sets its own, so this is rarely used. |
| `threads` | `1` | dbt runs one model at a time. | The SQLite catalog allows one writer at a time; parallel writes fail with `database is locked` (DESIGN.md §5). |
| `extensions` | `ducklake`, `sqlite` | DuckDB extensions to load. | DuckLake tables, with the catalog stored in SQLite. Installed once by `make install`. |
| `attach[].path` | `ducklake:sqlite:$METRICS_DATA_DIR/catalog.sqlite` | Attaches the lake's catalog. | `METRICS_DATA_DIR` is set by the Makefile and by tests (a temporary lake). |
| `attach[].alias` | `lake` | The name the lake is attached under. | Matches `database: lake`. |
| `attach[].options.data_path` | `$METRICS_DATA_DIR/lake/` | Where DuckLake writes Parquet files. | Must match the path stored in the catalog, hence always via `make`. |
| `attach[].options.data_inlining_row_limit` | `0` | Always write Parquet files. | By default DuckLake stores inserts of 10 rows or fewer inside the catalog; turning that off keeps every partition a real folder. |

## Macros

| Macro | What it does | Example |
|---|---|---|
| `generate_schema_name` | Uses the configured schema as-is, instead of dbt's default `<target schema>_<schema>`. | `+schema: base` → `base`, not `main_base` |
| `generate_alias_name` | Strips the layer prefix from the model name to get the table name. Model files keep the prefix because dbt model names must be unique. An explicit `alias` wins. | `base_invoice_lines` → `base.invoice_lines`; `core_metrics_daily_revenue` → `core_metrics.daily_revenue` |
| `net_revenue_matches_raw` | A data test, not a naming rule: calculates net revenue again from `raw` and returns the days, countries and plan tiers where the tested table differs ([ADR-0012](../docs/adr/0012-net-revenue-second-calculation.md)). With `--event-time-start/--event-time-end` it checks only those days. | on `core_metrics.revenue_events` and `core_metrics.daily_revenue` |
| `record_test_results` | The `on-run-end` hook: adds the result of every data test of the run to `checks.test_results` (below). | |

In dbt commands and `ref()` use the **model name** (`base_invoice_lines`); in SQL use the **table name** (`base.invoice_lines`).

## Results of the data tests (`checks.test_results`)

Every build adds one row per data test on a model, in `make lake`, `make dbt` and Dagster ([ADR-0013](../docs/adr/0013-record-test-results.md)). Rows are only added.

| Column | What it is |
|---|---|
| `run_id`, `run_at` | The dbt run, and when it started (UTC) |
| `table_name`, `check_name` | The tested table (`core_metrics.daily_revenue`) and the test |
| `from_day`, `before_day` | The days checked, `before_day` not included. Null: no limit on that side. Only tests with `meta: {only_built_days: true}` have days; all others read the whole table in every build |
| `status` | `pass`, `warn`, `fail`, `error` (the test itself broke) or `skipped` (something before it failed, so it says nothing) |
| `failures` | How many rows the test returned; null if it didn't run |

A later result replaces an earlier one only for the days it checked. So the last known result for a day is the newest row per test that covers it:

```bash
make sql Q="select check_name, status, run_at from checks.test_results where table_name = 'core_metrics.daily_revenue' and coalesce(from_day <= '2026-11-03', true) and coalesce(before_day > '2026-11-03', true) qualify row_number() over (partition by check_name order by run_at desc) = 1"
```

**`pass` means that the table passed when it was last tested, not that nothing changed since.** `dbt run` rebuilds tables without testing them, and a build that is killed halfway adds no rows, so after either one the newest result is older than the table. A normal `make lake` or `make dbt` that runs to its end puts that right for the days it builds.

# ADR-0013: The result of every data test is kept in the lake

Status: Accepted (2026-12-29)

## Context

Whoever reads a table can't tell whether it passed its data tests. dbt writes the results to `run_results.json`, which the next dbt command overwrites. Dagster keeps its asset checks, but only for its own runs, not for `make lake`, and a reader of the lake doesn't have Dagster's database.

## Decision

- **An `on-run-end` hook in dbt adds one row per data test on a model to `checks.test_results`**, in the lake, at the end of each run, also of one that failed.
- **It keeps the days that were checked** for a test that looks only at the days being built (`net_revenue_matches_raw`, ADR-0012). All other tests read the whole table each time.
- **Rows are only added.** The newest one that covers a day is the last known result for it. `dbt/README.md` has the columns and the query.
- **`checks` is not a layer.** No model reads it, and it has no metric.

## Alternatives considered

- **Read `run_results.json`.** It holds the last command only, and in Dagster it is in a folder per run.
- **Dagster's database.** `make lake` doesn't write there, and readers would need Dagster.
- **dbt's `store_failures`.** It keeps the rows that failed, not that a test passed.
- **Only the newest result per test.** Smaller, but a build of one day would replace the result of all other days.

## Consequences

- The writer is dbt itself, so there is still one writer to the lake at a time.
- Each run adds a small file. `make lake-reset`, and `make run` with new data, delete the table with the lake.
- `dbt run` builds without tests and adds nothing, and neither does a build that is killed halfway. The newest result is then older than the table, and a reader can't see that from this table alone.
- Tests on a source and single SQL tests (`tests/*.sql`) aren't recorded. There are none today.
- If the hook fails, the run fails, though the tables are built.

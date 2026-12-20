# PR #70, round 1 review

Reviewed head: 27ae0264664fa1ad38c8cf5cd96591eb2f140022 (branch claude/project-thread-kozee2).

Issue #65 (experiment_visitors and metrics), part of epic #61; contract in ADR-0009 §6–9. Two commits on top of `origin/main`: `fb98281` (the issue) and `27ae026` (base README follow-ups from PR #69's review).

## 1. Verdict

**APPROVE.** `core_metrics_experiment_visitors.sql` implements ADR-0009 §7–8 exactly. The window is `>= first_exposure_time` and `< first_exposure_time + interval 168 hours`. The earliest trial in the window is `converted_time`, and each visitor is counted once (grouped per experiment and visitor). A trial before the exposure is ignored, but a later one in the window counts. The ghost is dropped by the inner join from `exposed`. A visitor with two or more variants gets `variant` NULL and `excluded = true`, and the first exposure is `min(event_time)`. Times stay plain UTC `TIMESTAMP` and `first_exposure_date` is a plain `::date` cast, with no time-zone shift. The semantic model, measures and four metrics match the issue word for word. The meta keys follow the existing metrics and the API's `GOVERNANCE_FIELDS`. The test values are hand-worked, match the issue's list, and pass. Dagster treats the table as a whole table with `REFRESH_WHOLE_TABLE`, and the ClickHouse sink leaves it out. Every list the issue names is updated. `make test` passes. There are no must-fix items. I have three small suggestions.

## 2. Change map

| File | What it does now |
|---|---|
| `dbt/models/core_metrics/core_metrics_experiment_visitors.sql` (new) | Whole table (`materialized='table'`). `exposed`: per (experiment, visitor), `count(distinct variant)`, `min(variant)`, `min(event_time)`. `trials`: `base_conversions` where `event_name = 'trial_started'`. `attributed`: an inner join on `visitor_id` and the window `[first, first + 168 h)`, then `min(trial time)`. Output: `variant` only if one variant was seen, `excluded = variants_seen > 1`, `first_exposure_time`, `first_exposure_date = ::date`, `converted = converted_time is not null`, `converted_time`. |
| `dbt/models/core_metrics/_experiment_visitors.yml` (new) | Column tests: unique `experiment \|\| ':' \|\| visitor_id`; `(variant is null) = excluded` and `(converted_time is not null) = converted` as model-level `accepted_values [true]`; 6 × `not_null`. Semantic model: entity `experiment_visitor`, `expr: experiment \|\| ':' \|\| visitor_id`; `agg_time_dimension: first_exposure_date`; dimensions `experiment` and `variant`; three `agg: sum` case measures. Four metrics, each with meta owner `ajay`, `certified: true` and synonyms, and no currency. |
| `dbt/models/core_metrics/README.md` | Intro and "Today" line; new "Experiment table" section (columns, rules, tests); semantic model and metrics section with the golden values. |
| `dbt/models/base/README.md` | PR #69 follow-ups: the dedupe sentence (values break ties within a batch; same-id, different-value rows are an app bug) and a wider `not_null` row. |
| `docs/STRUCTURE.md` | Adds `test_experiments.py` and removes the "#65 not yet built" roadmap row. |
| `tests/test_experiments.py` (new) | 7 tests on its own lake (experiment + revenue fixture, built 11-01..11-09). |
| `tests/test_orchestration.py` | Asset graph adds `core_metrics/experiment_visitors` (unpartitioned, deps `base/exposures` and `base/conversions`). New test: `partitions_def is None` and `automation_condition is REFRESH_WHOLE_TABLE`. Asset-check count 9. ClickHouse comments. `test_materialize_one_day_then_a_range` leaves `experiment_visitors` out of its first whole-table step. |
| `tests/test_metrics_api.py` | Metric count 11 → 15 (health and `/metrics`). `/dimensions`: both experiment dimensions apply to exactly the 4 experiment metrics; `__excluded` and `__first_exposure_date` aren't listed. |
| `tests/test_mcp_server.py` | Both metric-name lists add the four metrics. `TOOLS` is unchanged, correctly, because the fifth tool belongs to #66. |
| `tests/test_dbt_ducklake.py` | `test_each_layer_builds_its_table` adds `core_metrics.experiment_visitors`, which builds empty from the empty base tables. |

## 3. Flow

```mermaid
flowchart TD
  BE[(base.exposures<br/>daily, one row per event_id)] --> EX[exposed: per experiment, visitor<br/>count distinct variant, min variant, min event_time]
  BC[(base.conversions)] --> TR[trials: event_name = trial_started]
  EX --> AT[attributed: inner join on visitor_id<br/>first <= t < first + 168 h<br/>min t per experiment, visitor]
  TR --> AT
  EX --> OUT[left join attributed<br/>variant = only variant else NULL<br/>excluded = variants_seen > 1<br/>converted = converted_time not null]
  AT --> OUT
  OUT --> T[(core_metrics.experiment_visitors<br/>whole table)]
  T --> SM[semantic model experiment_visitor<br/>metric_time = first_exposure_date]
  SM --> M[experiment_visitors / _conversions / _conversion_rate / _excluded_visitors]
  M --> API[Metrics API /metrics, /dimensions; MCP list_metrics]
  D[Dagster: any day of base/exposures or base/conversions updated] -->|REFRESH_WHOLE_TABLE| T
```

## 4. Tests

| File | Passed | Failed | Skipped |
|---|---|---|---|
| tests/test_analysis_doc.py | 1 | 0 | 0 |
| tests/test_auto_refresh.py | 14 | 0 | 0 |
| tests/test_base_experiments.py | 5 | 0 | 0 |
| tests/test_base_models.py | 7 | 0 | 0 |
| tests/test_clickhouse_replace_partition.py | 0 | 0 | 8 |
| tests/test_clickhouse_sink.py | 0 | 0 | 19 |
| tests/test_core_metrics.py | 15 | 0 | 0 |
| tests/test_dbt_ducklake.py | 11 | 0 | 0 |
| tests/test_experiments.py (new) | 7 | 0 | 0 |
| tests/test_fresh.py | 11 | 0 | 0 |
| tests/test_generator.py | 36 | 0 | 0 |
| tests/test_landing.py | 9 | 0 | 0 |
| tests/test_landing_sensor.py | 14 | 0 | 0 |
| tests/test_mcp_server.py | 12 | 0 | 0 |
| tests/test_metrics_api.py | 39 | 0 | 0 |
| tests/test_orchestration.py | 9 | 0 | 0 |
| tests/test_presentation_revenue.py | 4 | 0 | 0 |
| tests/test_raw_loading.py | 6 | 0 | 0 |
| tests/test_services_stop.py | 8 | 0 | 0 |

The per-file counts come from `pytest --co` (235 collected = 208 + 27). The 27 skips are the two ClickHouse files, because no server was running. This PR changes no ClickHouse code; it only adds comments to the ClickHouse assertions in `test_orchestration.py`, which ran and passed.

The new tests, checked against the issue's list:

- `test_one_row_per_exposed_visitor_with_variant_exclusion_and_conversion`: 10 rows, all 8 columns per visitor. I checked every row against the fixture CSVs. For example, v10 is 11-01 15:00 + 168 h = 11-08 15:00, which is the trial's exact time, so it is not converted. v6 is 11-03 08:00 + 168 h = 11-10 08:00, which is after 11-09 23:59:59, so it is converted. v3's 11-01 08:00 trial is before its 09:00 exposure, and its 11-03 09:00 trial is the one kept. v5 sees control at 11:00 and try_it_free at 12:00, so it is NULL and excluded with first exposure 11:00. Issue ✓.
- `test_metricflow_by_variant`: control (5, 3, 0.6, 0), try_it_free (4, 3, 0.75, 0), NULL (0, 0, empty, 1). Issue ✓.
- `test_metricflow_totals`: 9 / 6 / 0.666667 / 1. This goes beyond the issue.
- `test_metricflow_by_first_exposure_day`: visitors 4 / 2 / 2 / 1 on 11-01..04, excluded 1 on 11-02. Conversions 2 / 1 / 2 / 1, which I checked by hand: 11-01 v1 and v3; 11-02 v7; 11-03 v6 and v9; 11-04 v8. Issue ✓.
- `test_metricflow_by_experiment`: 9 visitors for `pricing_button_text`.
- `test_rerun_after_a_changed_day_gives_the_same_table`: re-lands 11-02 as a new batch (atomic `.tmp` and `os.replace`). raw 11-02 = 5 + 1 + 5 = 11 rows. It rebuilds the base 11-02 day and the whole table, and the table is identical. Issue ✓.
- `test_the_table_is_whole_not_partitioned`: checks the column list only. See suggestion 2.
- `test_experiment_visitors_is_a_whole_table_refreshed_when_any_upstream_day_changes` (orchestration): unpartitioned, `REFRESH_WHOLE_TABLE`, label `any_dep_updated`. Issue ✓.
- Asset-check count 9, which I counted in the YAML: 1 unique, 2 accepted_values and 6 not_null.

## 5. What I ran

- `make test` in the checkout gave `208 passed, 27 skipped, 718 warnings in 279.28s (0:04:39)`, EXIT 0. Lint, format and the README table check all passed. The ClickHouse tests skipped because no server was running.
- `git diff origin/main...HEAD`. I read every changed file, plus `packages/orchestration/definitions.py` (translator, `REFRESH_WHOLE_TABLE`, `WHOLE_TABLES`), `scripts/fresh.py` (`record_build`), `scripts/services.sh` (`fresh_data`), the Makefile's `lake-build`, and `packages/metrics_api/service.py` (`GOVERNANCE_FIELDS`).
- An SQL probe in in-memory DuckDB (nothing written to disk). It ran the model's SQL, with the Jinja stripped, on synthetic rows:
  - Visitor z had exposures at 10:00 and 09:00 on 11-01 (first = 09:00), and trials at 11-08 08:59:59 and 09:00:00. Result: converted, at 08:59:59. The trial at exactly 168 h is excluded.
  - Visitor y had only a non-`trial_started` event, so it is not converted.
  - Visitor x was in experiments a and b, with one trial in both windows. Result: converted in both (see question 1).
  - `typeof(first_exposure_time)` = `TIMESTAMP` and `typeof(first_exposure_date)` = `DATE`.
- I didn't run the API walkthrough. `/metrics` and `/dimensions` are covered by `test_metrics_api.py` on the shared lake, and the experiment endpoints belong to #66. I didn't run `make run`, `lake-reset` or `generate` against the main `data/`.

## 6. Acceptance criteria

| Criterion | Evidence | Met |
|---|---|---|
| Whole table from `base.exposures` and `base.conversions` | `config(materialized='table')`; reads only `ref('base_exposures')` and `ref('base_conversions')`; no `event_time` config, so refs aren't microbatch-filtered (the rerun test builds it with `--event-time-start/end` and still gets 10 rows) | yes |
| `variant`: only variant, else NULL + `excluded` | SQL lines 47–48; v5 row; tested by `(variant is null) = excluded` | yes |
| `first_exposure_time` = min, `first_exposure_date` = its date | `min(event_time)` and `::date` on a plain TIMESTAMP (no tz shift); v1 (11-01 10:00, not the later 11-02 09:00) | yes |
| `converted` = `first <= t < first + 168 h`, earliest = `converted_time`, counted once | SQL lines 37–41; v9 same second ✓, v10 exactly 168 h ✗, v3 earlier trial ignored, v8 duplicate counted once; probe | yes |
| Ghost ignored | Inner join from `exposed`; 10 rows | yes |
| Semantic model: entity expr, metric_time = first_exposure_date, dimensions | `_experiment_visitors.yml:66-80` | yes |
| Measures: the issue's three case expressions, `agg: sum` | YAML `:81-93`, character for character | yes |
| Four metrics, ratio = conversions / visitors | YAML `:95-153` | yes |
| Meta: owner ajay, certified, synonyms incl. "conversion rate", "trial rate", "A/B test", no currency | The ratio metric has all three synonyms. No `currency`, and no `revenue_timing`, which is consistent with `chargeback_rate` (no currency) and with `GOVERNANCE_FIELDS` (both come back as null) | yes |
| Test values: 10 rows; 5/3/0.6; 4/3/0.75; 1 excluded; NULL row 0/0; by day 4/2/2/1; rerun | `tests/test_experiments.py` | yes |
| Dagster: whole table, `REFRESH_WHOLE_TABLE` | Translator returns it for non-microbatch models; new orchestration test | yes |
| Lists updated: metric count 11→15, `/dimensions`, MCP lists, `test_each_layer_builds_its_table`, asset graph | All in the diff | yes |
| ClickHouse skips it | `tables_from_manifest` == `["daily_revenue", "revenue_events"]`; copies == `REVENUE_COPIES` | yes |
| Docs: core_metrics README; "wherever the metric list lives" | core_metrics README updated. The DESIGN.md metric list (§ experiment metrics) and the ADR already describe the four metrics, from #62 | yes |
| `make test` passes | §5 | yes |

### The `test_materialize_one_day_then_a_range` change

The test used to materialize every whole dbt table first, from raw only. `experiment_visitors` is the first whole table that reads daily base tables. At that step `base.exposures` and `base.conversions` haven't been built in this test's lake (raw holds the fixture's header-only files), so dbt would fail on a missing relation. Leaving the table out of that step is justified, and it doesn't hide a real bug:

- **Fresh `make run` (FRESH=1):** `fresh_data` runs `make lake-build`, which is `generate`, `raw_loader load-all` and `dbt build --full-refresh` over everything. Generated days carry header-only exposures and conversions (#63), so the base tables and `experiment_visitors` are all built, empty, before Dagster starts. `record-build` then records `experiment_visitors` once as unpartitioned. Dagster never sees it before its upstreams.
- **Landing sensor:** `experiment_visitors` is requested only by `REFRESH_WHOLE_TABLE` (`any_deps_updated`). By then `base.exposures` or `base.conversions` has just materialized, and the other one exists from the build.
- **The remaining edge case** is a lake built before #63/#64, started with `FRESH=0`, with no experiment landing files, where only one of the two base tables comes to exist. In that case the rebuild would fail until the other one exists. That belongs to #63/#64 (header-only files), not to this PR.

The comment in the test says "which this test never builds". Its later steps select `[RAW, *DAILY_TABLES]`, so that is accurate.

## 7. Findings

### Must-fix

None.

### Suggestions

1. **A rebuild can run twice when the app lands both tables for a day** (`packages/orchestration/definitions.py:130`). The landing sensor starts `raw/exposures` and `raw/conversions` as separate runs. When `base/exposures` D finishes while `raw/conversions` D is still queued for the `lake_writer` pool, `~any_deps_in_progress()` only looks at the direct deps, so `experiment_visitors` rebuilds, and then rebuilds again after `base/conversions` D. The final result is correct; the first rebuild is wasted work. It's cheap at the app's volume, so I'd leave it as it is. If you want to remove it, the `eager_any_day` trick of `any_deps_match(any_deps_in_progress())` one level up would do it.
2. **`test_the_table_is_whole_not_partitioned` checks only the column list** (`tests/test_experiments.py:104`). Its comment promises "no daily partition folders", but nothing asserts that. Either assert that the DuckLake table has no partition key (for example via `ducklake_partition_info`, or no `event_date=` folder under the table's data path), or rename the test to something like `test_the_table_has_the_adr_columns`. The orchestration test already proves the Dagster side.
3. **The `_file desc` tie-break is still in `base_exposures.sql:27` / `base_conversions.sql:27`**. The README no longer mentions it after this PR's follow-up commit, so the docs are now correct. The code still carries a tie-break that never separates two rows. This is cosmetic: drop it or add a one-line comment.

### Questions for Ajay

1. **One trial counts for every experiment the visitor was in.** `base.conversions` has no `experiment` column, so a visitor exposed to experiments A and B within 7 days converts in both from a single `trial_started`. This follows from ADR-0009 §7 ("a visitor converted if they have a trial_started …") and is what the code does. The ADR doesn't say it explicitly, though. It doesn't matter with one experiment (`pricing_button_text`); worth a sentence in the ADR if more experiments are planned.

## 8. Not checked

- The Dagster walkthrough (`make run FRESH=0 …`, an app day landing, `REFRESH_WHOLE_TABLE` firing live). The asset graph and the condition are covered by `test_orchestration.py`, but I didn't run them live.
- The API walkthrough on a throwaway `DATA`. `/metrics` (15) and `/dimensions` are covered by tests; the experiment endpoints are #66.
- The epic's end-to-end numbers (517/47, 483/57). Those need exp-assignments and #66.
- The ClickHouse tests (27 skipped, no server). The PR doesn't change ClickHouse code; the ClickHouse assertions in `test_orchestration.py` ran.
- CI status on GitHub.

# PR #69, round 1 review

Reviewed head: 42394711b41dbeb9f05ed3e3686161f18dfd9a1b (branch claude/project-thread-kozee2).

Issue #64 (base models and fixture), part of epic #61; contract in ADR-0009 §5. Two commits on top of `origin/main` (`79128f9`): `b2dcf9a` (the issue) and `4239471` (follow-ups from PR #68's review).

## 1. Verdict

**APPROVE.** `base_exposures` and `base_conversions` copy the base README's microbatch block exactly, and their YAML sets `config: event_time: event_date`. Each keeps one row per `event_id`, and the pick is deterministic. `event_time` comes out as a plain `TIMESTAMP` from `strptime(..., '%Y-%m-%dT%H:%M:%SZ')`. Both models read only `raw`, with no joins and no business rules. The fixture matches the issue's table row by row. The issue's tests are there, with the arithmetic in comments, and `make test` passes. The Makefile and AGENTS.md follow-ups correctly fix PR #68's suggestions 1 and 2. There are no must-fix items. I have three small suggestions.

## 2. Change map

| File | What it does now |
|---|---|
| `dbt/models/base/base_exposures.sql` (new) | Microbatch on `event_date` (README block, byte-for-byte). `qualify row_number() over (partition by trim(event_id) order by _batch desc, _file desc, event_time desc, experiment desc, variant desc, visitor_id desc) = 1`. Output: `event_id`, `event_time` (`strptime(trim(...))::timestamp`), `event_date`, `experiment`, `variant`, `visitor_id`, all trimmed. |
| `dbt/models/base/base_conversions.sql` (new) | Same shape. `event_name` is lower-cased and trimmed. |
| `dbt/models/base/_base_experiments.yml` (new) | Both models: `config: event_time: event_date`; `event_id` unique and not null; `event_time`, `event_date` and `visitor_id` not null, plus `experiment`/`variant` (exposures) and `event_name` (conversions); `event_name` accepted values `[trial_started]`; a model-level `accepted_values` on `event_time::date = event_date`, values `[true]`, `quote: false`. |
| `tests/fixtures/experiments/` (new) | 10 exposures files and 9 conversions files, 11-01..11-09, plus a README with the counts. |
| `tests/test_base_experiments.py` (new) | 5 tests on its own lake (below). |
| `tests/test_dbt_ducklake.py` | `EXPERIMENT_FIXTURE`, `EXPERIMENT_WINDOW` (11-01..11-10), and `write_experiment_landing_and_load_raw()`. It copies the app files atomically, then runs the revenue fixture and loads raw. #65 reuses it. `test_each_layer_builds_its_table` adds `base.exposures` and `base.conversions`. |
| `tests/test_base_models.py` | `BASE_ROWS`: exposures 0 and conversions 0, because the revenue fixture's days are header-only. |
| `tests/test_orchestration.py` | Asset graph: `base/exposures` and `base/conversions` are daily, with their raw upstreams. Asset-check counts are 8 each; I counted 8 and 8 in the YAML myself. |
| `tests/test_landing.py` | The `make lake` app-file test now puts its row on its own folder's day, because the new base test would otherwise fail the build. |
| `dbt/models/base/README.md` | Experiment events paragraph; the dedupe sentence; tests table rows for the expression test and `trial_started`. |
| `docs/STRUCTURE.md` | Adds the new test file and fixture folder, and removes the "#64 not yet built" row. |
| `Makefile:226` | `$(if $(filter 1,$(IF_EMPTY)),--if-empty)`: only `IF_EMPTY=1` skips. |
| `AGENTS.md:79` | The `undrop` example now says it touches only the generator's tables (`GENERATOR_TABLES`). |

## 3. Flow

```mermaid
flowchart TD
  F[tests/fixtures/experiments/*] -->|copy, .tmp + os.replace| L[landing/exposures, landing/conversions]
  RF[landing.py fixture<br/>revenue 11-01..03] -->|header-only app file only where none| L
  L --> RL[raw_loader: one day = all batches<br/>+ event_date, _batch INTEGER, _file = file name]
  RL --> R[(raw.exposures / raw.conversions)]
  R -->|source event_time: event_date<br/>dbt filters to the batch day| B1[base_exposures / base_conversions<br/>microbatch, day]
  B1 --> D[qualify row_number over trim event_id<br/>latest _batch, then values desc]
  D --> T[strptime ... ::timestamp, trim, lower event_name]
  T --> X[(base.exposures / base.conversions<br/>partitioned by event_date)]
  X --> TST[tests: unique/not_null event_id,<br/>not_null, trial_started,<br/>event_time::date = event_date]
```

## 4. Tests

| File | Passed | Failed | Skipped |
|---|---|---|---|
| tests/test_analysis_doc.py | 1 | 0 | 0 |
| tests/test_auto_refresh.py | 14 | 0 | 0 |
| tests/test_base_experiments.py (new) | 5 | 0 | 0 |
| tests/test_base_models.py | 7 | 0 | 0 |
| tests/test_clickhouse_replace_partition.py | 0 | 0 | 8 |
| tests/test_clickhouse_sink.py | 0 | 0 | 19 |
| tests/test_core_metrics.py | 15 | 0 | 0 |
| tests/test_dbt_ducklake.py | 11 | 0 | 0 |
| tests/test_fresh.py | 11 | 0 | 0 |
| tests/test_generator.py | 36 | 0 | 0 |
| tests/test_landing.py | 9 | 0 | 0 |
| tests/test_landing_sensor.py | 14 | 0 | 0 |
| tests/test_mcp_server.py | 12 | 0 | 0 |
| tests/test_metrics_api.py | 39 | 0 | 0 |
| tests/test_orchestration.py | 8 | 0 | 0 |
| tests/test_presentation_revenue.py | 4 | 0 | 0 |
| tests/test_raw_loading.py | 6 | 0 | 0 |
| tests/test_services_stop.py | 8 | 0 | 0 |

I took the per-file counts from `pytest --co` (227 collected, which is 200 + 27). The 27 skips are the two ClickHouse files: no server was running on 8123. The PR doesn't touch ClickHouse.

The new tests, checked against the issue's list (all values are hand-set, with the arithmetic in comments):

- `test_raw_keeps_every_landed_row_and_base_one_per_event` covers raw 13 / base 12 exposures and raw 10 / base 9 conversions. It also checks that the only duplicate ids are `exp_v7_1` (2) and `conv_v8_1` (2), and the rows per day after dedupe. The issue asks for this.
- `test_event_time_is_a_plain_utc_timestamp` checks v3 = `2026-11-01 09:00:00`, `event_date` 11-01, and that `duckdb_columns` reports `TIMESTAMP` for both tables (not `TIMESTAMP WITH TIME ZONE`). It also checks that v6's 23:59:59 trial stays on 11-09. The issue asks for this.
- `test_rebuilding_one_day_gives_the_same_rows` reloads raw 11-02 and rebuilds only 11-02, and gets 13/12/10/9 again. This is the issue's rerun test.
- `test_an_event_in_the_wrong_days_folder_fails_the_build`: an event at 11-03 00:00:01 filed under 11-02 fails `accepted_values_base_exposures_event_time_date_event_date`. This goes beyond the issue and proves the ADR §5 test works.
- `test_the_app_files_replace_the_header_only_ones_on_the_revenue_days`: landing holds exactly the fixture's 10 and 9 files, so `fixture` added no placeholder on 11-01..03. `base.invoice_lines` = 6.
- The lists the issue names are updated: `BASE_ROWS` and `test_each_layer_builds_its_table`. So are the asset graph and the asset-check counts in `test_orchestration.py`.

## 5. What I ran

- `make test` in the checkout: `200 passed, 27 skipped, 716 warnings in 250.70s (0:04:10)`, EXIT 0. Lint, format and the README table check passed. The ClickHouse tests skipped because no server was running.
- `git diff origin/main...HEAD`. I compared the two `config(...)` blocks with the base README's block: they are identical, down to the trailing comma.
- A probe on a throwaway lake (`/tmp/pr69probe`, since deleted), using the test helpers (`run`, `connect`) and the real raw loader. In `exposures/event_date=2026-11-02` I put:
  - batch-0001 with ` e1 ` (padded) as `control` and `e1` as `treat` in the same file;
  - batch-0002 with `e2` at `23:59:59`.

  I built `base_exposures` for 11-02 with `--full-refresh`, then again without it. Both builds returned exit 0 and gave the same rows: `e1 … treat` (the padded and unpadded ids are deduped as one, and the tie is broken by values, `treat` > `control`) and `e2 2026-11-02 23:59:59` on 11-02. `typeof(event_time)` = `TIMESTAMP` both times.
- I checked the fixture by hand against the issue's table (§6 below), and the fixture README's file and row counts against the files.
- I didn't run `make run`, `lake-reset` or `make generate` against the main `data/`.

## 6. Acceptance criteria

| Criterion | Evidence | Met |
|---|---|---|
| Both models are microbatch with the README's config | `base_exposures.sql:10-20` and `base_conversions.sql:10-20` match `dbt/models/base/README.md` lines 32-44 exactly | yes |
| YAML `config: event_time: event_date` | `_base_experiments.yml:7-8`, `:39-40` | yes |
| Typed: `strptime(event_time, '%Y-%m-%dT%H:%M:%SZ')`, a plain timestamp | SQL line 34 / 33; `duckdb_columns` = `TIMESTAMP` in the test and in my probe | yes |
| Deduplicated on `event_id`, deterministically | `qualify row_number()` over `trim(event_id)`, latest `_batch` first, ties broken by every value column; `unique` test; the probe gave the same row on two builds | yes |
| YAML tests as listed: `event_id` unique and not null; `visitor_id` and `event_time` not null; `event_time::date = event_date`; `event_name` accepted `trial_started` | All present. It adds `event_date`, `experiment`, `variant` and `event_name` not null, which is harmless. The expression test is model-level `accepted_values` `[true]`, because there is no `dbt_utils` | yes |
| No joins or business rules in base | Each model reads one source and only trims, lower-cases, parses and dedupes | yes |
| Fixture matches the issue | v1 control 11-01 10:00 + 11-02 09:00, trial 11-02 10:00 ✓; v2 control 11-01 12:00 ✓; v3 try_it_free 11-01 09:00, trials 11-01 08:00 + 11-03 09:00 ✓; v4 try_it_free 11-02 10:00 ✓; v5 control 11:00 + try_it_free 12:00 on 11-02 ✓; v6 control 11-03 08:00, trial 11-09 23:59:59 ✓; v7 control 11-02 13:00 in batch-0001 **and** batch-0002 of 11-02 (`exp_v7_1`), trial 13:30 ✓; v8 try_it_free 11-04 09:00, trial 11-04 10:00 twice (`conv_v8_1`, same file) ✓; v9 exposure and trial both 11-03 14:00:00 ✓; v10 control 11-01 15:00, trial 11-08 15:00 (168 h) ✓; ghost trial 11-04 11:00, no exposure ✓. Header-only: exposures 11-05..09, conversions 11-05..07 ✓; every day 11-01..09 has a file for both tables ✓ | yes |
| Fixture README exists, and its counts are right | Exposures 10 files / 4+6+2+1 = 13 raw / 12 base; conversions 9 files / 1+2+2+3+1+1 = 10 raw / 9 base. All checked against the files | yes |
| Row counts hold; reruns give the same counts | `test_raw_keeps_…`, `test_rebuilding_one_day_…` | yes |
| `BASE_ROWS` and `test_each_layer_builds_its_table` updated | Both in the diff | yes |
| Docs: `dbt/models/base/README.md` | In the diff. The Configuration section needs no change, because the block is the standard one | yes |
| `make test` passes | §5 | yes |
| Follow-up commit | `filter 1` makes `IF_EMPTY=0` or an `IF_EMPTY` set in the shell behave as off. `lake-build` still passes `IF_EMPTY=1` (Makefile:220). The AGENTS.md sentence now matches `saas_files()` and `GENERATOR_TABLES` | yes |

## 7. Findings

### Must-fix

None.

### Suggestions

1. **The `_file desc` tie-break is redundant, and the README describes it wrongly** (`base_exposures.sql:28`, `base_conversions.sql:28`, `dbt/models/base/README.md:18`). The raw loader stores `_file` as the file name (`path.name`, `raw_loader.py:165`), and one day's folder has one file per batch number. Within one `_batch`, `_file` is therefore always the same, so this tie-break never separates two rows. The README says rows "in the same batch are told apart by file name, then by their values". Only the values ever decide. Drop `_file` from the `order by` and the README sentence, or leave a comment that it is belt-and-braces. Either way the result is still correct and deterministic.
2. **When the same `event_id` arrives in one batch with different values, the kept row is chosen by value order**, for example `variant desc`. My probe kept `treat` over `control`. That is deterministic, which is what the issue asks for, but it is arbitrary. Duplicate ids with different content would be an app bug, so a short comment saying so would help the next reader. A `warn` test would be a bigger change, not needed here.
3. **The README's tests table says the `not_null` row covers only `event_date`** (README:71). The new models also put `not_null` on `event_time`, `visitor_id`, `experiment`, `variant` and `event_name`. The id row (`unique`, `not_null` on the id) and the new rows mostly cover this. Listing "`event_time`, `visitor_id` on exposures and conversions" in the `not_null` row would make the table complete. This is cosmetic.

### Questions for Ajay

None.

## 8. Not checked

- The Dagster walkthrough (`make run FRESH=0 …`, the landing sensor reloading an experiment day, and `eager_any_day` on the two new daily assets). The asset graph and the partitioning are covered by `test_orchestration.py`, but I didn't run them live.
- The `make generate ACCOUNTS=50` / `make lake` walkthrough on a throwaway `DATA`. The tests and my helper-based probe cover the base models, and the generator path didn't change in this PR, apart from the `IF_EMPTY` filter, which I read but didn't run.
- The ClickHouse tests (27 skipped, no server). The PR doesn't touch ClickHouse.
- CI status on GitHub.

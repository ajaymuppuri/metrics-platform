# Epic draft: experiment results

Draft for design review, not locked. Nothing is filed as issues until Ajay locks it. Ajay accepted the three open decisions (7, 8, 10) on 2026-12-20. Revised 2026-12-18 after a first design review, and 2026-12-20 after design review round 1 on this PR.

## Goal

metrics-platform imports the exposures and trial starts that the exp-assignments app writes ([exp-assignments epic #6](https://github.com/ajaymuppuri/exp-assignments/issues/6)). It answers "is `try_it_free` beating `control`?" with the same numbers in MetricFlow, the Metrics API and Claude.

Example: after `make simulate VISITORS=1000` (exp-assignments, seed 42) and a Dagster refresh, `GET /experiments/pricing_button_text/results` shows control 517 visitors and 47 trials, try_it_free 483 and 57, a +2.71-point lift and p = 0.16. Claude's `get_experiment_results` returns the same.

## Decisions

1. **Two daily raw tables, `exposures` and `conversions`**, with the columns and time format fixed in exp-assignments #6, landed by the app in `data/landing/<table>/event_date=<UTC day>/batch-NNNN.csv`. One line each in `RAW_TABLES`. A day can get more batches later, including batches just after midnight that land in the previous day's folder; the landing sensor reloads the day either way.
2. **The generator owns only its revenue tables.** Batch numbering, `make undrop`, the status line and the "is landing empty" checks in `generate` and `make lake` look only at those tables. Today they look at every folder, so the app's files could be deleted by `undrop` or make `generate` refuse to run.
3. **Empty experiment tables on a fresh history.** `generate` and `fixture` write a header-only `exposures` and `conversions` file into every generated day that has none, with the app's exact headers; `drop` doesn't. Without them `raw.exposures` never exists and `dbt build` fails. `base_exposures` and `base_conversions` are daily and read these days, so the header-only files also keep their days from being blocked as missing. The AGENTS.md rule "every daily table has a file for every day" holds for generated days; days the app writes are covered by the app's own header-only batch (exp-assignments #8), and days with neither stay unloaded: only that `base` day stays unbuilt, which is harmless because `experiment_visitors` is a whole table and its rebuild doesn't wait for missing days.
4. **No experiment registry.** Experiments and variants come from the exposures. The variant named `control` is the baseline.
5. **base:** `base_exposures` and `base_conversions`, microbatch on `event_date`, deduplicated on `event_id`. `event_time` is parsed with `strptime(..., '%Y-%m-%dT%H:%M:%SZ')` into a plain UTC timestamp (no time zone), and a test checks `event_time::date = event_date`.
6. **core_metrics: one whole table, `experiment_visitors`**, one row per experiment and visitor. First exposure and the 7-day window cross days, so a daily table can't compute them. Dagster already rebuilds whole tables when any upstream day changes, and every rerun rebuilds it from scratch, so reruns give the same numbers. It isn't daily, so it gets no ClickHouse copy.
7. **Attribution (accepted by Ajay 2026-12-20):** a visitor converted if they have a `trial_started` with `first_exposure_time <= trial_time < first_exposure_time + 168 hours`, counted once. A trial in the same second as the exposure counts. A trial before the exposure doesn't, but a later one inside the window does. Visitors whose window hasn't closed yet count as not converted so far; this is documented, not filtered.
8. **Visitors exposed to two variants (accepted by Ajay 2026-12-20)** stay in the table with `variant` NULL and `excluded = true`. The visitor and conversion metrics leave them out, and a fourth metric counts them.
9. **Metrics**, YAML next to the table, primary entity `experiment_visitor`, `metric_time` = first exposure date: `experiment_visitors`, `experiment_conversions`, `experiment_conversion_rate` (ratio) and `experiment_excluded_visitors`. Excluded visitors are left out by the measure expressions, all `agg: sum`: visitors `case when not excluded then 1 else 0 end`, conversions `case when not excluded and converted then 1 else 0 end`, excluded `case when excluded then 1 else 0 end`. Not a metric filter, so `excluded` doesn't become a dimension, and a variant with no conversions gets 0, not NULL. Dimensions `experiment_visitor__experiment` and `__variant`. Governance meta: owner ajay, certified, synonyms such as "conversion rate", "trial rate" and "A/B test", no currency.
10. **Statistics (accepted by Ajay 2026-12-20):** a fixed-horizon, two-sided two-proportion z-test at 95% (z = 1.959964). The p-value is `math.erfc(|z| / sqrt(2))` with the pooled SE, and the interval for the difference uses the unpooled SE. No new dependency, no sequential testing, no sample-ratio check. Statistics are `null` with a `reason` when the pooled SE is 0, the control rate is 0 (relative lift), there is no `control` variant, or control is the only variant.
11. **API:** `GET /experiments` lists experiments with their variants and visitor counts (excluded visitors left out, and counted separately). `GET /experiments/{key}/results` takes optional `start` and `end` on the first exposure date. It returns per variant visitors, conversions and rate, then for each non-control variant the absolute and relative lift, the interval and the p-value, plus the excluded count. **Units:** every rate, lift and interval bound is an unrounded fraction in the JSON (a lift of 2.71 points is `0.0271`; a relative lift of 29.8% is `0.298`); rounding happens only in prose and in test comparisons. The MCP tool returns the same JSON. **Date range:** `start` and `end` are inclusive dates on `first_exposure_date`, as `/query/run` treats them; `start > end` returns 422. **Known key:** a key is known if it has any exposure at all, in any date range. Checking the key is a second query without dates. A known key with no visitors in the range, or whose visitors in range are all excluded, returns 200 with an empty `variants` list, an empty `comparisons` list, the excluded count, and a top-level `reason: "no_visitors"`. It runs one MetricFlow query grouped by experiment and variant and picks the key in Python, so the path never goes into a `where` string. An unknown key returns 404 `unknown_experiment`.
12. **MCP:** a fifth tool, `get_experiment_results(experiment, start?, end?)`, calling the same service function in-process.
13. **`make run` (FRESH=1) and `make lake-reset` delete the app's events too.** Stop the app or point its `EVENTS_DIR` elsewhere first. Documented in the README and the ADR.
14. **ADR-0009** records all of this, including the contract shared with exp-assignments.

## Data model

| Table | Grain | Columns |
|---|---|---|
| `raw.exposures` | as landed | `event_id`, `event_time`, `experiment`, `variant`, `visitor_id`, plus `event_date`, `_batch`, `_file` |
| `raw.conversions` | as landed | `event_id`, `event_time`, `visitor_id`, `event_name`, plus `event_date`, `_batch`, `_file` |
| `base.exposures` | one row per `event_id` | `event_id`, `event_time` (UTC timestamp), `event_date`, `experiment`, `variant`, `visitor_id` |
| `base.conversions` | one row per `event_id` | `event_id`, `event_time`, `event_date`, `visitor_id`, `event_name` |
| `core_metrics.experiment_visitors` | experiment × visitor | `experiment`, `visitor_id`, `variant` (NULL if excluded), `excluded`, `first_exposure_time`, `first_exposure_date`, `converted`, `converted_time` |

Test cases, fixture rows and their hand-worked expected values go in sub-issues 3, 4 and 5, not in the epic (Ajay's preference).

## Trace: what already exists that this touches

Each item goes into the sub-issue whose change would break it.

- Landing writers and deleters: the generator (`generate`, `fixture`, `drop`/`undrop` in `packages/generator/landing.py`; `cmd_undrop_saas` deletes the highest batch across every landing folder), the wipe in `make run`, `make lake-reset`, `make reset`, and the exp-assignments app (outside writer).
- Tests that list every raw table: `EXPECTED_RAW_TABLES` and the asset graph in `tests/test_orchestration.py`, `DAILY_ROWS`/`FULL_ROWS` in `tests/test_raw_loading.py`, `EVERY_TABLE` in `tests/test_landing_sensor.py`, the `daily` set in `tests/test_fresh.py`, the file count in `tests/test_landing.py`, `BASE_ROWS` in `tests/test_base_models.py`, the counts in `tests/fixtures/revenue/README.md`.
- Tests that list layers, metrics and tools: `test_each_layer_builds_its_table` in `tests/test_dbt_ducklake.py`, the metric count and `/dimensions` in `tests/test_metrics_api.py`, `TOOLS` in `tests/test_mcp_server.py`.
- The revenue fixture that `landing.py fixture` copies, which backs `starting_history` (`tests/conftest.py`).
- `scripts/fresh.py` and the Makefile's "is landing empty" checks (`make lake`, `generate`), which today look at every landing folder.
- ClickHouse copies only daily `core_metrics` tables (`test_every_copied_table_has_clickhouse_ddl`): `experiment_visitors` is a whole table, so no change.

## Sub-issues

| # | Title | Scope | Depends on |
|---|---|---|---|
| 1 | Experiment results 1/5: decision record | ADR-0009; DESIGN §3, §5, §6, §8, §9; STRUCTURE; ROADMAP; the AGENTS.md rule exception. Docs only | none |
| 2 | Experiment results 2/5: landing and raw | Generator owns only its tables; header-only files in `generate` and `fixture`; `RAW_TABLES`; raw sources; the raw-table lists in the trace | none |
| 3 | Experiment results 3/5: base models | `base_exposures`, `base_conversions`, their YAML and tests; `test_dbt_ducklake` layer test | 2 |
| 4 | Experiment results 4/5: experiment_visitors and metrics | The whole table, semantic model, four metrics, experiment fixture and its own test lake up to 11-09; `test_orchestration` whole-table test; `test_metrics_api` metric count and dimensions | 3 |
| 5 | Experiment results 5/5: API and MCP | `/experiments`, `/experiments/{key}/results`, `get_experiment_results`, the statistics tests, `test_mcp_server` tool list, README | 4 |

1 and 2 can run in parallel: 1 touches docs only.

## Done when

- [ ] In this order: `make run` here; then exp-assignments' service and app with `EVENTS_DIR` set to the absolute path of this repo's `data/landing`; then `make simulate VISITORS=1000`. After the next Dagster refresh, `/experiments/pricing_button_text/results` shows 517/47 and 483/57. Running `simulate` again with the same seed adds no new visitors (same IDs), so the counts stay the same.
- [ ] Claude's `get_experiment_results` returns the same numbers
- [ ] A fresh `make run` with the app stopped still builds, with empty experiment tables
- [ ] `make test` passes locally and in CI

## Out of scope

Sequential testing, sample-ratio checks, more than one conversion event, revenue per visitor, linking visitors to accounts, a presentation table, ClickHouse copies, filtering out visitors whose window is still open, and changes to exp-assignments.

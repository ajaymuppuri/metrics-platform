# ADR-0009: Experiment results from the exp-assignments app

Status: Accepted (2026-12-20)

## Context
The [exp-assignments](https://github.com/ajaymuppuri/exp-assignments) app assigns visitors to experiment variants and records who sees a variant (an exposure) and who starts a trial (a conversion). Its epic #6 fixes the files it writes. Epic #61 here imports those files and answers *"is `try_it_free` beating `control`?"* with the same numbers in MetricFlow, the Metrics API and Claude through MCP.

This is the first data metrics-platform doesn't generate itself. Until now the generator owned every landing folder; now a second writer, outside this repo, writes into `data/landing/`. This record fixes the contract with the app, who owns which folder, the data model, the attribution and statistics rules, and the API and MCP shapes. Sub-issues #62 to #66 build on it.

Example: after `make simulate VISITORS=1000` in exp-assignments (seed 42) and a Dagster refresh, `GET /experiments/pricing_button_text/results` shows control 517 visitors and 47 trials, `try_it_free` 483 and 57, a lift of +2.71 points and p = 0.16.

## Decision

### 1. Two daily raw tables, `exposures` and `conversions`
The landing contract shared with exp-assignments (its #6):

| Table | Columns |
|---|---|
| `exposures` | event_id, event_time, experiment, variant, visitor_id |
| `conversions` | event_id, event_time, visitor_id, event_name |

- `event_time` is UTC, written as `%Y-%m-%dT%H:%M:%SZ` (for example `2026-11-01T09:00:00Z`).
- One folder per UTC day of `event_time`: `data/landing/<table>/event_date=<day>/batch-NNNN.csv`, as for the revenue tables (ADR-0008).
- Files are written atomically: a temporary `.name.tmp` in the same folder, then a rename. A half-written file is never read.
- A day the app runs gets a batch even without events: a header-only file (exp-assignments #8).
- A day can get more batches later, including batches written just after midnight that land in the previous day's folder. The landing sensor reloads the day either way.
- `conversions.event_name` has one value, `trial_started`.

Each table is one line in `RAW_TABLES`, so the raw assets and the landing sensor follow without other changes.

### 2. The generator owns only its revenue tables
Landing folders have owners:

| Folder | Owner |
|---|---|
| The twelve revenue tables of ADR-0008 | The generator (`make generate`, `drop`, `undrop`, `fixture`) |
| `exposures`, `conversions` | The exp-assignments app (apart from the header-only files of decision 3 and the opt-in sample below) |

One exception (#77), so a machine where the app has never run has results to show: `make lake EXPERIMENTS=sample` delivers the hand-written experiment (`tests/fixtures/experiments/`) into the two folders. It is off by default, adds new batches only, and refuses, before writing anything, when the folders hold anything but the generator's header-only files or the sample itself. A header-only batch counts as the generator's only if it is `batch-0001.csv` with exactly the bytes the generator writes. The sample stays until the next wipe (decision 13): if the app writes there afterwards, its events are counted together with the sample's.

Batch numbering, `make undrop`, the status line and the "is landing empty" checks in `generate` and `make lake` look only at the generator's tables. Before this, they looked at every folder, so `undrop` could delete an app file (it deletes the highest batch number across landing) and `generate` could refuse to run because app files were there.

### 3. Empty experiment tables on a fresh history
`generate` and `fixture` write a header-only `exposures` and `conversions` file, with the app's exact headers, into every generated day that has none. `drop` doesn't. Without them `raw.exposures` never exists when the app hasn't run, and `dbt build` fails. The header-only files also keep the days of the daily `base_exposures` and `base_conversions` from being blocked as missing.

The AGENTS.md rule "every daily table has a landing file for every generated or dropped day" holds for generated days. Days the app writes are covered by its own header-only batch. A day with neither stays unloaded: only that `base` day stays unbuilt. That is harmless because `experiment_visitors` is a whole table, and its rebuild (`REFRESH_WHOLE_TABLE`) has no missing-dependency check. A future daily model on `base.exposures` or `base.conversions` would need a file for every day.

### 4. No experiment registry
Experiments and variants come from the exposures. The variant named `control` is the baseline.

### 5. base
`base_exposures` and `base_conversions` are microbatch on `event_date`, with the layer's standard config, and deduplicated on `event_id`. `event_time` is parsed with `strptime(event_time, '%Y-%m-%dT%H:%M:%SZ')` into a plain UTC `timestamp` (no time zone). A test checks `event_time::date = event_date`. No joins or rules, as for every `base` model.

### 6. core_metrics: one whole table, `experiment_visitors`
One row per experiment and visitor. First exposure and the 7-day window cross days, so a daily table can't compute them. Dagster already rebuilds whole tables when any upstream day changes, and each rebuild starts from scratch, so reruns give the same numbers. It isn't daily, so it gets no ClickHouse copy (the ClickHouse sink copies only daily `core_metrics` tables: `packages/orchestration/clickhouse_sink.py`).

### 7. Attribution
A visitor converted if they have a `trial_started` with

`first_exposure_time <= trial_time < first_exposure_time + 168 hours`

counted once, however many trials fall in the window. A trial in the same second as the exposure counts. A trial before the exposure doesn't, but a later one inside the window does. `converted_time` is the earliest trial in the window. Visitors whose window hasn't closed yet count as not converted so far; this is documented, not filtered. Trials from visitors who were never exposed are ignored. Conversions carry no experiment, so one trial converts the visitor in every experiment whose window it falls in.

### 8. Visitors exposed to two variants
They stay in the table with `variant` NULL and `excluded = true`. The visitor and conversion metrics leave them out, and a fourth metric counts them.

### 9. Metrics
YAML next to the table, primary entity `experiment_visitor` (`experiment || ':' || visitor_id`), `metric_time` = `first_exposure_date`.

| Metric | Type | Measure (all `agg: sum`) |
|---|---|---|
| `experiment_visitors` | simple | `case when not excluded then 1 else 0 end` |
| `experiment_conversions` | simple | `case when not excluded and converted then 1 else 0 end` |
| `experiment_conversion_rate` | ratio | `experiment_conversions` / `experiment_visitors` |
| `experiment_excluded_visitors` | simple | `case when excluded then 1 else 0 end` |

Excluded visitors are left out by the measure expressions, not a metric filter, so `excluded` doesn't become a dimension, and a variant with no conversions gets 0, not NULL. Dimensions: `experiment_visitor__experiment` and `experiment_visitor__variant`. Governance meta: owner `ajay`, certified, synonyms such as "conversion rate", "trial rate" and "A/B test", no currency.

### 10. Statistics
A fixed-horizon, two-sided two-proportion z-test at 95% (z = 1.959964), for each non-control variant against `control`:

- pooled rate `p = (x_c + x_t) / (n_c + n_t)`, pooled SE `sqrt(p (1 − p) (1/n_c + 1/n_t))`, `z = (r_t − r_c) / SE`;
- p-value `math.erfc(|z| / sqrt(2))`;
- interval for the difference `(r_t − r_c) ± 1.959964 × SE_u`, with the unpooled SE `sqrt(r_c (1 − r_c) / n_c + r_t (1 − r_t) / n_t)`;
- absolute lift `r_t − r_c`, relative lift `(r_t − r_c) / r_c`.

The standard library is enough: no new dependency. No sequential testing, no sample-ratio check. Statistics are `null` with a `reason` when:

| Reason | When | What is null |
|---|---|---|
| `zero_variance` | the pooled SE is 0 | z, p-value, interval |
| `control_rate_zero` | the control rate is 0 | relative lift only |
| `no_control` | no variant is named `control` | every comparison: `comparisons` is empty and the response's top-level `reason` says why |
| `control_only` | `control` is the only variant | every comparison: `comparisons` is empty and the response's top-level `reason` says why |

### 11. Metrics API
- `GET /experiments` lists experiments with their variants and visitor counts (excluded visitors left out, and counted separately).
- `GET /experiments/{key}/results?start=&end=` returns, per variant, visitors, conversions and rate; then, for each non-control variant, the absolute and relative lift, the interval and the p-value; plus the excluded count.
- **Units:** every rate, lift and interval bound is an unrounded fraction in the JSON. A lift of 2.71 points is `0.0271`; a relative lift of 29.8% is `0.298`. Rounding happens only in prose and in test comparisons.
- **Date range:** `start` and `end` are optional, inclusive dates on `first_exposure_date`, as `/query/run` treats them. `start > end` returns 422.
- **Known key:** a key is known if it has any exposure at all, in any date range; a second query without dates checks it. An unknown key returns 404 `unknown_experiment`. A known key with no visitors in the range, or whose visitors in range are all excluded, returns 200 with an empty `variants` list, an empty `comparisons` list, the excluded count and a top-level `reason: "no_visitors"`.
- The service runs one MetricFlow query (`experiment_visitors`, `experiment_conversions`, `experiment_excluded_visitors` grouped by experiment and variant) and picks the key in Python, so the path never goes into a `where` string.

### 12. MCP
A fifth tool, `get_experiment_results(experiment, start?, end?)`, calls the same service function in-process and returns the same JSON as the API.

### 13. `make run` and `make lake-reset` delete the app's events
`make run` (with the default `FRESH=1`) and `make lake-reset` wipe `data/landing/`, including `exposures` and `conversions`. Stop the app, or point its `EVENTS_DIR` elsewhere, first. The README says so too.

### 14. This record
This ADR records the decisions above, including the contract shared with exp-assignments. Changing the contract needs a change here and in exp-assignments.

## Data model

| Table | Grain | Columns |
|---|---|---|
| `raw.exposures` | as landed | `event_id`, `event_time`, `experiment`, `variant`, `visitor_id`, plus `event_date`, `_batch`, `_file` |
| `raw.conversions` | as landed | `event_id`, `event_time`, `visitor_id`, `event_name`, plus `event_date`, `_batch`, `_file` |
| `base.exposures` | one row per `event_id` | `event_id`, `event_time` (UTC timestamp), `event_date`, `experiment`, `variant`, `visitor_id` |
| `base.conversions` | one row per `event_id` | `event_id`, `event_time`, `event_date`, `visitor_id`, `event_name` |
| `core_metrics.experiment_visitors` | experiment × visitor | `experiment`, `visitor_id`, `variant` (NULL if excluded), `excluded`, `first_exposure_time`, `first_exposure_date`, `converted`, `converted_time` |

## Known limits
- **Peeking.** The test is fixed-horizon. Looking at the results every day and stopping when p < 0.05 inflates the false-positive rate well above 5%. Decide the sample size first, or read daily results as progress only.
- **Several variants against control, no correction.** Each non-control variant is tested against `control` at 95% with no multiple-comparison correction, so with more variants the chance that one of them looks significant by luck grows.
- **Open windows.** Visitors first exposed in the last 7 days haven't had their full window yet and count as not converted so far, so recent rates read low. Use `end` at least 7 days before the latest data for a settled read.
- **Late events restate earlier results.** A late batch for an old day rebuilds the whole table, so earlier answers can change.
- **Small samples.** The interval uses the unpooled SE and the p-value the pooled SE, so on a handful of visitors they can disagree (an interval clear of 0, or past ±1, with p above 0.05, or a zero-width interval when one rate is 0 and the other 1). Read the p-value, and treat tiny samples as anecdotes.
- **No sample-ratio check** and no sequential testing.
- **One conversion event** (`trial_started`); no revenue per visitor and no link from visitors to accounts.

## Alternatives considered
- **A daily `experiment_visitors`:** fits the microbatch pattern, but first exposure and the 7-day window cross days, so one day's rows depend on other days.
- **An experiment registry (a seed or a landing table):** would name experiments and their control explicitly, but the app doesn't publish one; the exposures already carry experiment and variant.
- **Dropping visitors who saw two variants:** simpler, but they would disappear silently. Keeping them with `excluded = true` makes them countable.
- **A metric filter for exclusion:** would make `excluded` a dimension and give NULL for a variant without conversions; measure expressions avoid both.
- **scipy or statsmodels for the test:** a new dependency for one formula; `math.erfc` gives the same p-value.
- **Putting the key into the MetricFlow `where`:** one query fewer, but the path would reach a query string. Grouping by experiment and picking the key in Python avoids it.

## Consequences
- metrics-platform depends on a contract with another repo; changing columns, the time format or the folder layout needs both sides.
- The generator no longer treats every landing folder as its own; anything that counts or deletes landing files must check the owner first.
- Every rebuild of `experiment_visitors` reads all of `base.exposures` and `base.conversions`. Fine at the app's volume; revisit if it grows large.
- Results have no ClickHouse copy and no `presentation` table.
- The metric count grows by four, and the MCP server has five tools.

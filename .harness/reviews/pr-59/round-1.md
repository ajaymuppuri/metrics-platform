# PR #59, round 1 review

Reviewed head: `26e0183b6c9d9f0272b639a2c81db6f146a0e32e` (branch `claude/project-thread-cozoe4`). No issue or epic: the PR description's "What changed" bullets are the acceptance criteria.

## 1. Verdict

**CHANGES NEEDED.** Everything the two new bullets name exists and behaves as stated, but the second bullet lists "the tests and fixtures that list every table" and misses three tests that fail when a raw table is added.

## 2. Change map

| File | What it does now |
|---|---|
| `AGENTS.md` (lines 79-80) | "When planning, also decide" gains two items: (1) who else writes into or deletes from `data/landing/` and the lake, and who owns each folder, with `undrop` / `cmd_undrop_saas` as the example; (2) the tests and fixtures that enumerate every table, metric or tool and so change with a new one. |

## 3. Flow

The change is to a planning checklist, so this is the flow the bullets describe: what a new table touches.

```mermaid
flowchart LR
  P[Plan a new table / metric / tool] --> W{Who writes landing / lake?}
  W --> G[generator: make generate / drop]
  W --> U[make undrop: cmd_undrop_saas<br/>deletes max batch across all folders]
  W --> X[make run wipe, lake-reset, reset]
  W --> O[outside writers]
  P --> T{Tests that enumerate}
  T --> T1[test_orchestration: EXPECTED_RAW_TABLES, asset graph]
  T --> T2[test_dbt_ducklake: test_each_layer_builds_its_table]
  T --> T3[tests/fixtures/revenue -> starting_history]
  T --> T4[test_metrics_api: count 11, /dimensions]
  T --> T5[test_mcp_server: TOOLS]
  T -.missing.-> M1[test_raw_loading: DAILY_ROWS / FULL_ROWS]
  T -.missing.-> M2[test_landing_sensor: EVERY_TABLE]
  T -.missing.-> M3[test_fresh: daily set]
```

New in this PR: the two checklist items (W and T branches). Dotted edges are what the list leaves out.

## 4. Tests

| File | Passed | Failed | Skipped |
|---|---|---|---|
| tests/test_analysis_doc.py | 1 | 0 | 0 |
| tests/test_auto_refresh.py | 14 | 0 | 0 |
| tests/test_base_models.py | 7 | 0 | 0 |
| tests/test_clickhouse_replace_partition.py | 0 | 0 | 8 |
| tests/test_clickhouse_sink.py | 0 | 0 | 13 |
| tests/test_core_metrics.py | 15 | 0 | 0 |
| tests/test_dbt_ducklake.py | 10 | 0 | 0 |
| tests/test_fresh.py | 10 | 0 | 0 |
| tests/test_generator.py | 36 | 0 | 0 |
| tests/test_landing.py | 5 | 0 | 0 |
| tests/test_landing_sensor.py | 14 | 0 | 0 |
| tests/test_mcp_server.py | 12 | 0 | 0 |
| tests/test_metrics_api.py | 39 | 0 | 0 |
| tests/test_orchestration.py | 8 | 0 | 0 |
| tests/test_presentation_revenue.py | 4 | 0 | 0 |
| tests/test_raw_loading.py | 6 | 0 | 0 |
| tests/test_services_stop.py | 8 | 0 | 0 |

Last line of `make test`: `189 passed, 27 skipped, 633 warnings in 181.17s (0:03:01)` (lint and README check passed first).

Skipped: the 21 ClickHouse tests (no server on 8123). The change doesn't touch ClickHouse or any code, so none of the skips matter here; nothing in `make test` reads AGENTS.md.

## 5. What I ran

"How to run it for review" (build a lake, start the API) doesn't apply: the change is AGENTS.md only. The evidence is the reads below.

```
$ git diff origin/main...HEAD --stat
 AGENTS.md | 2 ++
```

### Bullet 1: writers and deleters of landing / lake

```
$ grep -n "def cmd_undrop_saas" -A12 packages/generator/landing.py
334:def cmd_undrop_saas() -> None:
335:    files = saas_files()
336:    batch = max(batch_number(p) for p in files)
...
339:    last = [p for p in files if batch_number(p) == batch]
340:    for path in last:
341:        path.unlink()
$ grep -n "def saas_files" -A1 packages/generator/landing.py
217:def saas_files() -> list[Path]:
218:    return sorted(landing_root().glob("*/*/batch-*.csv"))     # every table folder
$ grep -n "^run:\|^lake-reset:\|^reset:\|^drop:\|^undrop:\|^generate:\|rm -rf" Makefile
114:run: dagster-config ## Wipe and rebuild fresh data (FRESH=0 keeps it), ...
221:generate: ...   226:drop: ...   229:undrop: ## Delete the last batch from data/landing
235:lake-reset: ## Delete the lake: landing files, DuckLake tables and catalog
237:	rm -rf $(DATA)/landing $(DATA)/lake $(DATA)/catalog.sqlite $(DATA)/catalog.sqlite-*
240:reset: lake-reset ## Back to just-installed: also clears Dagster history, logs and dbt build files
```

### Bullet 2: tests and fixtures named

```
$ grep -n "EXPECTED_RAW_TABLES\|asset_graph" tests/test_orchestration.py
21:EXPECTED_RAW_TABLES = {  # raw_loader.RAW_TABLES, written out so a change to it is a deliberate edit
92:    graph = defs_module.defs.get_repository_def().asset_graph      # test_assets_mirror_the_lake_layers
118:    assert defs_module.raw_loader.RAW_TABLES == EXPECTED_RAW_TABLES
$ grep -n "test_each_layer_builds_its_table" tests/test_dbt_ducklake.py
145:def test_each_layer_builds_its_table(lake: Path):       # set equality on every lake table
$ grep -n "def write_landing_and_load_raw" -A6 tests/test_dbt_ducklake.py ; grep -n "write_landing_and_load_raw(data_dir)" tests/conftest.py
54:def write_landing_and_load_raw(data_dir): ... ("packages/generator/landing.py", ["fixture"]) ...
137:            write_landing_and_load_raw(data_dir)          # inside starting_history
$ grep -n "^FIXTURE" packages/generator/landing.py
58:FIXTURE = ROOT / "tests" / "fixtures" / "revenue"
$ grep -n "len(metrics) == 11\|/dimensions" tests/test_metrics_api.py
70:    assert len(metrics) == 11
170:    dims = {d["name"]: d for d in client.get("/dimensions").json()}
$ grep -n "TOOLS" tests/test_mcp_server.py
29:TOOLS = {"list_metrics", "describe_metric", "compile_metric_query", "run_metric_query"}
63:    assert {t.name for t in tools} == TOOLS
```

### Completeness: other tests that enumerate every table

```
$ grep -ln chargebacks tests/*.py      # then read each hit
tests/test_raw_loading.py:77:    assert set(results) == set(DAILY_ROWS) | set(FULL_ROWS)
    (test_every_table_loads_with_its_hand_counted_rows_per_day; DAILY_ROWS/FULL_ROWS at lines 25-37)
tests/test_landing_sensor.py:25: EVERY_TABLE = {"organizations", ..., "chargebacks"}
tests/test_landing_sensor.py:90:    assert set(ranges) == EVERY_TABLE   (test_first_tick_of_the_fixture_is_one_run_per_table)
tests/test_landing_sensor.py:245:   assert set(ranges) == EVERY_TABLE   (test_first_tick_without_a_lake_requests_everything)
tests/test_fresh.py:273-279:  daily = {"fx_rates", ..., "chargebacks"}; assert reloaded == {table: [new_day] for table in daily} | ...
    (test_a_day_dropped_before_the_first_tick_reaches_core_metrics)
tests/test_landing.py:120,124:  assert "17 files" in out / len(landed) == 17   (fixture file count)
tests/test_base_models.py:18-31: BASE_ROWS, one hand count per base table (iterated, not set-compared)
tests/test_orchestration.py:199: assert tables == ["daily_revenue", "revenue_events"]   (ClickHouse copies of daily core_metrics tables)
```

## 6. Acceptance criteria

| Criterion (PR description) | | Evidence |
|---|---|---|
| New item: who else writes into or deletes from `data/landing/` or the lake, and who owns each folder; `undrop` deletes the highest batch number across every landing folder | ✅ | AGENTS.md:79; "What I ran" > Bullet 1 (`cmd_undrop_saas` uses `saas_files()` = `*/*/batch-*.csv` across all tables; Makefile targets exist and do what's named) |
| New item: the tests and fixtures that list every table, metric or tool, which change with a new one | ❌ | AGENTS.md:80. Every name it gives is accurate ("What I ran" > Bullet 2), but it misses `DAILY_ROWS`/`FULL_ROWS` (test_raw_loading), `EVERY_TABLE` (test_landing_sensor) and the `daily` set (test_fresh), all of which fail on a new raw table ("What I ran" > Completeness) |
| `make test` passes | ✅ | Section 4 |

## 7. Findings

**[must-fix] AGENTS.md:80: the list of tests that enumerate every table is incomplete.** Adding a raw table (to `RAW_TABLES`, the generator and the fixture) also breaks:
- `tests/test_raw_loading.py::test_every_table_loads_with_its_hand_counted_rows_per_day` (`DAILY_ROWS` / `FULL_ROWS`, set equality at line 77),
- `tests/test_landing_sensor.py::test_first_tick_of_the_fixture_is_one_run_per_table` and `::test_first_tick_without_a_lake_requests_everything` (`EVERY_TABLE`, lines 25 and 90/245),
- `tests/test_fresh.py::test_a_day_dropped_before_the_first_tick_reaches_core_metrics` (the `daily` set, line 273).

Less strictly, it also changes the fixture's file count in `tests/test_landing.py` (`17 files`), `BASE_ROWS` in `tests/test_base_models.py` (no failure, but a new table goes unchecked), the hand counts in `tests/fixtures/revenue/README.md`, and, for a new daily `core_metrics` table, `tables == ["daily_revenue", "revenue_events"]` in `tests/test_orchestration.py::test_every_copied_table_has_clickhouse_ddl`. The point of the bullet is to make a planner find these up front, which is what the experiment epic's design missed. A list that looks complete but isn't will mislead in the same way. Fix: add the three hard failures, or, simpler and more durable, keep the current names as examples and add the way to find them all: "`grep -rn chargebacks tests/` finds every list of tables" (and the matching grep for a metric name and a tool name).

**[suggestion] tests/conftest.py:117 (not in this diff).** The `starting_history` docstring still says "The starting history (examples/landing)". It actually comes from the revenue fixture through `write_landing_and_load_raw`, as this PR says. There's no `examples/` folder. The PR is right and the docstring is stale; it's worth fixing in a later change.

## 8. Not checked

- Didn't build a lake or start the API/Dagster: docs-only change, so "How to run it for review" doesn't apply.
- ClickHouse tests skipped (no server on 8123); the change doesn't touch ClickHouse.
- Couldn't set the `harness/review` commit status: the GitHub proxy here refuses writes to `/statuses` (HTTP 403).
- The companion agents-harness PR (`plan-epic` checklist) is out of scope.

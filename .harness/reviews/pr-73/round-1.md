# PR #73, round 1 review

Reviewed head: 2f08d6335a1ecda56742f2dc2a6d984af07beab1 (branch claude/project-thread-kozee2).

Test-suite speed-up, no issue: the PR description's "What changed" bullets are the acceptance criteria. There are two commits on top of `origin/main`: `cef4003` (faster suite, same assertions) and `2f08d63` (Ajay's trim: the small-lake test runs 1 account over 8 days).

## 1. Verdict

**APPROVE.** Every test and every Python assertion from `origin/main` is still collected and checked. The only exception is the trim Ajay chose: the `accounts=10` case and the 20-day window are gone. The PR also adds five new assertions. `make test` passes in 191 s.

There are no must-fix items. I have three notes.

## 2. Coverage check (main vs head)

**Collected tests.** I ran `pytest --collect-only -q -n0` on an `origin/main` worktree (`/tmp/rev-main`, since removed) and on HEAD, then compared the test names with the file prefix stripped, so tests that moved files still match. Main has 255 and head has 254. The only difference is the trim:

```
< test_a_small_lake_without_rows_in_some_daily_tables_builds[10]
< test_a_small_lake_without_rows_in_some_daily_tables_builds[1]
> test_a_small_lake_without_rows_in_some_daily_tables_builds
```

**Assert lines.** I took every `assert`, `pytest.raises` and `pytest.fail` line in `tests/*.py`, normalised the lake fixture names (`lake`, `starting_history` and `tmp_path` all became `LAKE`), sorted them and diffed them. No line from main is missing. Head adds five:

- `assert generate < load < build` (make-lake dry run)
- `assert steps[generate].split()[-8:] == (...)` (make-lake dry run)
- `assert not (data / "landing" / "accounts").exists()` (the dry run writes nothing)
- `assert int(snapshots) > 1` (the concurrent reader saw more than one snapshot)
- `assert lake_net_revenue(LAKE) == EXPECTED_DAILY_NR` (after the concurrent write)

All hand-worked expected values (`EXPECTED_DAILY_NR`, 4,694.19 / 43.00 / -1.20, 4,633.89, -54.28 / -53.10 / 53.10, the experiment counts) moved byte for byte, along with their arithmetic comments.

## 3. Change map

| File | What it does now | Check |
|---|---|---|
| `tests/lakes.py` (new) | The shared helpers moved from `test_dbt_ducklake.py` unchanged: `run`, `connect`, `dbt_target`, `write_*_landing_and_load_raw`, the windows and `EXPECTED_DAILY_NR`. Adds `EXPERIMENT_MODELS` and `build_experiment_lake`. | `run()` still sends `DBT_TARGET_PATH` and `DBT_LOG_PATH` into the lake folder. |
| `tests/test_dbt_ducklake.py` | The seven read-only tests now take `starting_history` instead of a module lake. | `starting_history` is built exactly as the old `lake` fixture was (`write_landing_and_load_raw` plus `dbt build --full-refresh` with `HISTORY_WINDOW`). None of the seven writes: `mf query`, `mf validate-configs` and `scripts/lake.py`, whose write attempt is meant to fail. |
| `tests/test_dbt_rebuilds.py` (new) | Has its own module lake. The rebuild test restores only `core_metrics_daily_revenue` for 11-02..11-03 (the two corrupted days) and asserts `EXPECTED_DAILY_NR`. The concurrent test does a full refresh of `core_metrics_revenue_events+`. | The table the reader sums (`core_metrics.daily_revenue`) is in `revenue_events+`, so it is rewritten under the reader. `snapshots > 1` proves the reads overlapped commits. |
| `tests/test_small_lake.py` (new) | The trim: 1 account over 8 days (as-of 11-08, build 11-01..11-09). | The docstring's reasoning holds: a chargeback needs 7+ days and a card payment. The assert is unchanged. |
| `tests/test_core_metrics.py` | Missing-FX test: `--select +core_metrics_revenue_events`. The two late tests moved out. | The two `not_null_core_metrics_revenue_events_*` tests attach to a selected model, so they still run and fail. |
| `tests/test_core_metrics_late.py` (new) | The late refund / late lost chargeback test now starts from `+core_metrics_daily_revenue`. The refund-plus-chargeback test uses `+core_metrics_revenue_events`. | Each assert reads only `revenue_events` or `daily_revenue`, and both are in the selection. The later `base_refunds+` / `base_chargebacks+` rebuilds are unchanged. |
| `tests/test_base_experiments.py`, `test_experiments.py`, `test_experiment_results.py` | The lake fixture calls `build_experiment_lake` (`EXPERIMENT_MODELS`, `--indirect-selection cautious`). | See §4. |
| `tests/test_landing.py` | The make-lake test uses `make -n lake-build`, then runs `make generate IF_EMPTY=1` and `raw_loader load-all` for real. | See §5. |
| `pyproject.toml` | Three `filterwarnings` entries. | See §6. |
| Imports in `conftest.py`, `test_base_models.py`, `test_clickhouse_sink.py`, `test_mcp_server.py`, `test_metrics_api.py`, `test_orchestration.py` | Now `from lakes import ...` | Only imports and comments changed. |
| AGENTS.md, STRUCTURE.md, DESIGN.md §risks, `tests/fixtures/experiments/README.md` | The references point to `tests/lakes.py` and the new files. | See §7. |

## 4. Narrowed selections and `--indirect-selection cautious`

**What the experiment tests read.** Between them, the experiment files read `raw.*`, `base.exposures` and `base.conversions`, `base.invoice_lines` (one count: 6), `core_metrics.experiment_visitors` and the time spine (through MetricFlow). All of these are in `EXPERIMENT_MODELS`. The reruns inside those files select their own models and are unchanged. If a test read a table that wasn't built, it would error rather than pass, and all of them pass.

**What `cautious` leaves out.** The experiment YAML (`_base_experiments.yml`, `_experiment_visitors.yml`, `_time_spine.yml`) has no `relationships` test pointing at an unselected model, so every experiment test still runs. Only the `base_invoice_lines` relationships tests (to `base_subscriptions` and `base_accounts`) are skipped. They run in `starting_history` and in `test_dbt_rebuilds.py`'s lake, which hold the same revenue fixture rows.

**The empty revenue days.** The revenue models' empty days (11-04..11-05) are still built in `starting_history`.

## 5. Make-lake dry-run test

**How the dry run works.** `make -n` still executes recipe lines that contain `$(MAKE)`, so the nested `$(MAKE) generate IF_EMPTY=1` expands to the generator command line and is printed, not run. The `writers-running` guard line is printed and not executed.

**What it asserts.** The test asserts:

- the last 8 tokens of the generate line are exactly `generate --accounts 3 --days 2 --as-of 2026-12-02 --if-empty`, which proves that `lake-build` passes `--if-empty`;
- generate comes before `raw_loader.py load-all`, which comes before `dbt build --full-refresh`;
- nothing was written.

**How robust it is.** If the Makefile gains a default `--seed`, or reorders the flags, the test fails loudly rather than passing by mistake. That's acceptable.

**The real run.** `make generate IF_EMPTY=1` is the same target `lake-build` invokes, and the post-generate asserts (the "Generated 3 accounts" line, the app file kept with its one batch, raw rows 12-01 = 1, conversions empty) are all kept.

## 6. Warning filters

`ignore::DeprecationWarning:dagster.*` and the `get_sensor_def` `UserWarning` filter match on the module the warning is attributed to, so a Dagster deprecation raised from this repo's own calls (attributed to `definitions` and the like) still shows.

`ignore::dagster.BetaWarning` is by class, not by module. It also hides beta notices that come from this repo's own use of beta parameters (`backfill_policy`, `include_sources`). That is still Dagster's notice about Dagster's API, and the PR names both parameters, so this is not a problem.

The run's output has no warnings summary.

## 7. Parallel safety and docs

**Parallel safety.**

- Every lake that is written to is a per-file `tmp_path_factory` or `tmp_path` folder.
- `starting_history` is only read.
- dbt artifacts and logs go to `<lake>/dbt_target` and `<lake>/dbt_logs`.
- The make-lake test no longer runs dbt, so it no longer needs its `DBT_TARGET_PATH` override.
- `test_core_metrics_late.py` imports `NR` and `rows` from `test_core_metrics`. Importing that module is harmless: its tests aren't re-collected.

**Docs.**

- AGENTS.md Tests: `run()` now lives in `tests/lakes.py`. Correct.
- AGENTS.md "When planning": `test_each_layer_builds_its_table` is still in `tests/test_dbt_ducklake.py`. Correct.
- STRUCTURE's tests tree lists `lakes.py`, `test_dbt_rebuilds.py`, `test_small_lake.py` and `test_core_metrics_late.py`.
- The DESIGN risk row points to both files.
- The remaining `test_dbt_ducklake.py` mentions (ROADMAP line 14, DESIGN line 132 "Findings from the PR 1 compatibility check") are historical and still true.
- No broken reference.

## 8. Test run

```
$ time make test
ruff check / ruff format --check: pass
README.md package table is up to date.
227 passed, 27 skipped in 191.10s (0:03:11)
real 3m16.034s  user 10m4.433s  sys 0m39.103s
```

This matches the PR's 187.8 s. The 27 skipped are the ClickHouse tests: there is no server here, so they didn't run. They don't touch ClickHouse code, but `test_clickhouse_sink.py`'s import changed, and CI's `CLICKHOUSE_REQUIRED=1` run will cover it.

## 9. Must-fix

None.

## 10. Notes (non-blocking)

1. **Dropped implicit checks.** Two implicit checks are gone. Neither is a Python assertion, and each is covered elsewhere:
   - The old make-lake test also proved that a full `dbt build` passes on generated data plus an app-only day (exposures on 12-01). The small-lake test (generated data, no app file) and the experiment lakes (app files, `event_time::date = event_date`) now cover that.
   - The refund-plus-chargeback test no longer runs presentation's `unique`/`not_null` tests on its tiny edge-case dataset, because it builds only `+core_metrics_revenue_events`.

   Worth knowing, not worth the minutes.
2. **An import from a test module.** `test_core_metrics_late.py` imports `NR` and `rows` from `test_core_metrics`. That is the test-module-to-test-module import that `lakes.py` was created to remove. Moving `NR` and `rows` into `lakes.py` would be tidier.
3. **The concurrent-read assert.** `int(snapshots) > 1` depends on the reader completing at least two reads during a write of about 22 s. That's very likely, but if CI gets flaky here, this assert is the one to look at first.

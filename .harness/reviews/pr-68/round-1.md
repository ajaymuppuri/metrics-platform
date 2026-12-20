# PR #68, round 1 review

Reviewed head: 4ac0aa5a70e9e12ee3a460be2985b66f4ec6d6de (branch claude/project-thread-kozee2).

Issue #63 (landing and raw), part of epic #61; contract in ADR-0009 §1-3. One commit on top of `origin/main` (`79ed440`).

## 1. Verdict

**APPROVE.** Both raw tables load (empty on a fresh history), the generator's batch numbering, `undrop`, `status` and "is landing empty" checks now look only at its own twelve tables, and the header-only app files are written atomically into generated days that have none. The Makefile change keeps the generator's behaviour for `make lake`, `make generate` and `make run` (FRESH=1), and makes `make lake` with only app files generate the history. No destructive command changed: `lake-reset`, `reset` and `fresh.py wipe` are untouched, and `undrop` now deletes less, not more. `make test` passes. No must-fix items. There are four suggestions (one is a stale sentence in AGENTS.md) and one question.

## 2. Change map

| File | What it does now |
|---|---|
| `packages/orchestration/raw_loader.py` | `RAW_TABLES` gains `exposures` and `conversions` (daily), 14 tables in all. |
| `dbt/models/raw/_raw_sources.yml` | Declares both sources with `event_time: event_date`. |
| `packages/generator/landing.py` | `GENERATOR_TABLES` (the 12 revenue tables) and `APP_TABLES` (the app's exact headers). `saas_files()` globs only generator tables, so batch numbering, `cmd_undrop_saas`, `cmd_status_saas` and `last_landed_day` ignore app files. `generator_landed()` / `refuse_unless_empty()` replace the "any file in landing" check in `cmd_generate` and `cmd_fixture`. `write_app_placeholders()` writes a header-only `batch-0001.csv` per app table into each generated or fixture day that has no `batch-*.csv` of that table (through `write_csv`: `.tmp` then `os.replace`). New `generate --if-empty` flag prints "not generating" and exits 0 when the generator's history is there. |
| `Makefile` | `lake-build` always calls `make generate IF_EMPTY=1` instead of `ls -A $(DATA)/landing`; `generate` drops its own `ls -A` refusal and passes `--if-empty` when `IF_EMPTY` is set. |
| `scripts/fresh.py` | `summary_line` takes the latest day from generator tables only; `record_build` records dbt daily assets on the generator's days only (raw assets still on their own landed days). |
| Docs | `dbt/models/raw/README.md`, README (data folder, generator ownership, `lake`/`generate`/`undrop`/`landing` rows), DESIGN §3 landing layout and §7 raw assets (fourteen tables). `docs/STRUCTURE.md` already had the ownership rows from #62, so it isn't in this diff (the PR body lists it anyway). |
| Tests | `test_orchestration.py`, `test_raw_loading.py`, `test_landing_sensor.py`, `test_dbt_ducklake.py`, `test_fresh.py`, `test_generator.py`, `test_landing.py`; fixture README counts. |

## 3. Flow

```mermaid
flowchart TD
  L[make lake / make run FRESH=1] --> LB[lake-build]
  W[fresh.py wipe<br/>rm landing incl. app files<br/>unchanged] -.FRESH=1 only.-> LB
  LB --> G1["make generate IF_EMPTY=1<br/>landing.py generate --if-empty"]
  MG[make generate] --> G2[landing.py generate]
  G1 --> C{generator_landed?<br/>saas_config.json or any<br/>file in a generator table}
  G2 --> C
  C -- yes, --if-empty --> SKIP[print 'not generating', exit 0]
  C -- yes, no flag --> REF[exit 1: isn't empty, make lake-reset]
  C -- no: empty or app files only --> GEN[write 12 revenue tables, batch 1]
  GEN --> PH{for each app table x day:<br/>any batch-*.csv there?}
  PH -- yes: app day --> KEEP[leave alone]
  PH -- no --> HDR[write header-only batch-0001<br/>.tmp + os.replace]
  SKIP --> RAW[raw_loader load-all: 14 tables]
  HDR --> RAW
  KEEP --> RAW
  RAW --> DBT[dbt build --full-refresh]
  D[make drop / undrop / landing] --> SF[saas_files: generator tables only]
  SF --> N[batch number = max of generator batches;<br/>undrop deletes only those files]
```

New in this PR: the `generator_landed` check, the `--if-empty` path, the placeholder step and `saas_files` limited to generator tables. The wipe and `lake-reset` are unchanged.

## 4. Tests

| File | Passed | Failed | Skipped |
|---|---|---|---|
| tests/test_analysis_doc.py | 1 | 0 | 0 |
| tests/test_auto_refresh.py | 14 | 0 | 0 |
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

I took the per-file counts from `pytest --co` (222 collected). The `make test` summary is `195 passed, 27 skipped, 716 warnings in 277.19s`, and the 27 skips are exactly the two ClickHouse files (no server on 8123). The PR doesn't touch ClickHouse. Lint, format and the README table check passed.

New or changed tests, and whether the expected values are worked out by hand:

- `test_the_app_tables_exist_empty_on_the_revenue_fixture`: 0 rows each. Hand-set.
- `test_fixture_copies_...`: 17 + 2 × 3 = 23 files, with the exact header text. The arithmetic is in a comment.
- `test_generate_writes_header_only_app_files_on_every_day`: 14 days, 11-01..11-14. Also checks that `drop` writes none for 11-15.
- `test_undrop_deletes_the_last_generator_batch_and_keeps_the_app_file`: app batch 7 against generator batch 2. `status` doesn't count 7, `undrop` removes 0002, and the next `drop` is 0002 again.
- `test_generate_runs_beside_app_files_and_never_writes_over_them`: 1 + 12 exposures, 14 conversions, content unchanged, no file added. A second `generate` refuses, and `--if-empty` skips.
- `test_make_lake_generates_when_landing_has_only_app_files`: a real `make lake-build DATA=<tmp>`. raw holds `{2026-12-01: 1}` exposures and no conversions.
- `test_summary_and_record_build_use_the_generator_days_not_the_app_days`: 3 days, the app's 11-05 is left out of `base/fx_rates`, and `raw/exposures` gets its own 4 days.
- `test_drop_writes_the_next_day_as_a_full_generation_would`: now excludes the app placeholders from the comparison.
- The lists the issue names are all updated: `EXPECTED_RAW_TABLES` (and through it the asset graph), `DAILY_ROWS` (`{}` for both), `EVERY_TABLE`, the fixture count and README. The `daily` set in `test_fresh.py` is rightly unchanged, because `drop` doesn't write app files; a comment says so. `grep -rn chargebacks tests/` finds no other all-table list.

## 5. What I ran

- `make test` in the checkout: `195 passed, 27 skipped`, EXIT=0.
- Walkthrough A, in a throwaway `DATA=/tmp/pr68/a`; the main `data/` was never touched. Before generating, I put an app file `exposures/event_date=2026-12-18/batch-0007.csv` with one row there, then ran `make lake DATA=… ACCOUNTS=50 DAYS=5`.
  - It generated (it didn't skip because of the app file) and dbt reported `PASS=175 ERROR=0`.
  - Landing then had `exposures` batch-0001 on 12-16, 12-17, 12-19 and 12-20, the app's batch-0007 alone and unchanged on 12-18, and `conversions` batch-0001 on all 5 days.
  - `make sql`: `raw.exposures` = 1 row on 2026-12-18, and `raw.conversions` = 0 rows.
  - Rerun of `make lake`: `…/landing already has the generator's history; not generating`, then `PASS=175`.
  - `make generate` again: `…/landing isn't empty. To start over: make lake-reset`, make exit 2. Same message and failure as before the PR.
- Walkthrough B, in `DATA=/tmp/pr68/b`: `make generate ACCOUNTS=20 DAYS=5 AS_OF=2026-12-10`, then `make drop` (batch 0002, 12-11). I added an app file `exposures/event_date=2026-12-11/batch-0009.csv`.
  - `make landing`: `58 files, last batch 0002`. The app's 9 isn't counted.
  - `make undrop`: `Removed batch 0002 (10 files)`, and the app's batch-0009 is still there.
  - `drop` again gave batch 0002, and `undrop` removed it again. A third `undrop` gave `Only the first batch is left`. The app file survived every step.
- Deleted `/tmp/pr68` afterwards. I didn't run `make run` or `lake-reset` anywhere.

## 6. Acceptance criteria

| Criterion | Evidence | Met |
|---|---|---|
| Both raw tables load, empty on a fresh history, and `make lake` builds | `test_the_app_tables_exist_empty_on_the_revenue_fixture`; `DAILY_ROWS` `{}`; walkthrough A `PASS=175`, and `raw.conversions` exists with 0 rows | yes |
| The generator never deletes, renumbers or counts app files | `saas_files()` limited to `GENERATOR_TABLES` (landing.py:233-236); `test_undrop_…`; walkthrough B (batch 9 kept, numbering 0002, status excludes it) | yes |
| `generate` doesn't refuse because of app files; doesn't overwrite or add to an app day | `test_generate_runs_beside_app_files_…`; walkthrough A (batch-0007 alone on 12-18) | yes |
| Landing with only app files: `make lake` generates | `test_make_lake_generates_when_landing_has_only_app_files`; walkthrough A | yes |
| Header-only files atomic, app headers exact, `drop` writes none | `write_csv` (.tmp + `os.replace`); header strings typed out by hand in `test_landing.py` match ADR-0009 §1; `test_generate_writes_header_only_…` checks 11-15 | yes |
| `fresh.py` uses the generator's days | `test_summary_and_record_build_use_the_generator_days_not_the_app_days` | yes |
| Every test that lists raw tables updated; `make test` passes | §4 | yes |
| Docs: `dbt/models/raw/README.md`, README generator section | both in the diff, plus DESIGN §3/§7 | yes |
| Make behaviour unchanged for the generator | `make lake` on empty landing generates, and on a landed history it skips (walkthrough A rerun); `make generate` on a landed history refuses with the same message and a non-zero exit; `make run` FRESH=1 wipes (unchanged), then `lake-build` finds an empty landing and generates; FRESH=0 doesn't call `lake-build` | yes |

## 7. Findings

### Must-fix

None.

### Suggestions

1. **AGENTS.md:79 is now wrong.** It still says "`undrop` deletes the highest batch number across every landing folder (`cmd_undrop_saas` …)". After this PR it only looks at the generator's tables. Reword it to something like "before #63, `undrop` deleted the highest batch across every folder; now it looks only at the generator's tables", or pick a different example. AGENTS.md isn't in the "documentation moves with the code" table, so this isn't must-fix, but agents read it as a rule.
2. **`IF_EMPTY` is truthy for any value** (Makefile:226, `$(if $(IF_EMPTY),--if-empty)`). `make generate IF_EMPTY=0`, or an `IF_EMPTY` variable in the shell environment, would silently skip generating. The repo's other flags (`FRESH=0`, `CLICKHOUSE=0`) treat 0 as off, so this is surprising. `$(if $(filter 1,$(IF_EMPTY)),--if-empty)` matches that convention.
3. **The placeholder write could replace an app file in a narrow race** (landing.py:261-265). The check `any(folder.glob("batch-*.csv"))` and `os.replace(tmp, batch-0001.csv)` aren't one step. If the app lands its own `batch-0001.csv` for that day in between, the header-only file replaces it, which goes against "a day the app has written is never touched". This only happens if the app runs during `make lake`/`generate` and uses batch number 1. A no-overwrite rename (`os.link(tmp, path)` then unlink tmp, raising on `FileExistsError`) closes it.
4. **Stale wording.** The `generate` and `fixture` argparse help (landing.py:421-422) and the module docstring line 25 still say "into an empty landing folder". The `make lake` help (Makefile:208) still says "(if empty)", while README now says "if the generator's tables aren't there yet". The PR body lists STRUCTURE.md among the changed docs, but it isn't in the diff; it was already correct from #62.

### Questions for Ajay

None that block this PR. One for information only: after the generator writes a header-only `exposures/…/batch-0001.csv` into a day, the app might write its own `batch-0001.csv` there instead of numbering from 0002. That would replace the placeholder, which is harmless because the placeholder has no rows, but it decides whether suggestion 3 matters. I couldn't read exp-assignments #8: this session has no GitHub access to that repo.

## 8. Not checked

- The Dagster walkthrough (`make run FRESH=0 …`, `make drop DAYS=1`, sensor reload). The sensor's handling of the two new tables is covered by `test_landing_sensor.py` (`EVERY_TABLE`) and `test_fresh.py`, but I didn't run it live.
- `make run` FRESH=1 end to end. I reasoned through it from `services.sh` `fresh_data` (wipe, then `lake-build`) and covered the `lake-build` half with walkthrough A.
- The ClickHouse tests (27 skipped, no server). The PR doesn't touch ClickHouse.
- The exp-assignments side of the contract (#6, #8): no repo access.
- CI status on GitHub.

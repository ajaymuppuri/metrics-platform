# Round 1: issue #77

**Passed, 0 must-fix.**

0 must-fix, 3 suggestions. The sample gives the right numbers, a rerun changes nothing, and every way I tried to mix it with the app's events was refused. Reviewed head: `1d86872`.

## Change map

| File | What it does now |
|---|---|
| `packages/generator/landing.py` | New `sample` command: checks every app file, then adds the hand-worked experiment as new batches |
| `Makefile` | `EXPERIMENTS=sample` runs it before `generate`; any other value stops the build |
| `scripts/services.sh` | `make run` always builds without the sample |
| `tests/test_sample_experiment.py` | 9 tests: delivery, rerun, drop/undrop, refusals, a full build |
| `README.md`, `docs/`, fixture README | How to use it, the exception in ADR-0009, the roadmap entry |

## Flow

```mermaid
flowchart TD
  A["make lake EXPERIMENTS=sample"] --> B{"NEW: known value?"}
  B -- no --> X1["stop, nothing written"]
  B -- yes --> C["NEW: landing.py sample"]
  C --> D{"any file that isn't the generator's<br/>empty one or the sample's?"}
  D -- yes --> X2["refuse, name the file,<br/>nothing written"]
  D -- no --> E["add the missing sample files<br/>as the next batch"]
  E --> F["generate, if there is no history"]
  F --> G["load raw"] --> H["dbt build"]
  R["make run"] -- "NEW: EXPERIMENTS= (off)" --> F
```

## Tests

`make test`: `255 passed, 27 skipped in 295.77s`. The 27 skipped are the ClickHouse tests (no server here). CI ran them: `282 passed in 263.67s`, all checks green.

| Test file | Passed | Skipped |
|---|---|---|
| `test_sample_experiment.py` (new) | 9 | 0 |
| `test_clickhouse_sink.py`, `test_clickhouse_replace_partition.py` | 0 | 27 |
| the other 23 files | 246 | 0 |

The new full-build test takes 107 s alone (three builds). The CI job took 5m13s; the last two runs on `main` took 4m28s and 5m52s, so it doesn't slow CI in a way you'd notice.

## Acceptance criteria

| Criterion | | Evidence |
|---|---|---|
| `make lake EXPERIMENTS=sample` adds the fixture before loading | ✅ | "Build and rerun"; `test_make_lake_without_and_then_with_the_sample` |
| The numbers match the fixture's README | ✅ | "Build and rerun", "API"; I worked out z and p separately |
| Off by default, `make run` included | ✅ | same test; "Odd values and make run" |
| Refuses when the app has written `exposures` | ✅ | `test_refuses_app_events` and three more |
| Refuses when the app has written `conversions` | ✅ | "Refusals" (by hand: no test covers it, see suggestion 1) |
| Uses the small hand-worked fixture (decided) | ✅ | `test_an_empty_landing_folder_gets_the_fixtures_files_and_generate_fills_the_rest` |

## Findings

No must-fix.

1. **[suggestion]** `tests/test_sample_experiment.py:129`: no test covers a refusal for `conversions`. I made the check look only at `exposures` and all 9 tests still passed.
2. **[suggestion]** `packages/generator/landing.py:372`: a hidden `.batch-0001.csv.tmp` that the app is writing isn't noticed, and the sample writes over it.
3. **[suggestion]** `docs/adr/0009-experiment-results.md:37`: `docs/DESIGN.md:97` and `dbt/models/raw/README.md:9` still say only the app fills these folders.

## What I ran

### Build and rerun
```
$ make lake-reset; make lake EXPERIMENTS=sample ACCOUNTS=50
Sample experiment: 19 files added
Generated 50 accounts over 2026-11-01 .. 2026-12-25
raw.exposures all: 13 rows from 56 file(s)
raw.conversions all: 10 rows from 55 file(s)
Done. PASS=203 WARN=0 ERROR=0
base.exposures 12 rows, base.conversions 9 rows, core_metrics.experiment_visitors 10 rows
$ make lake EXPERIMENTS=sample ACCOUNTS=50
Sample experiment: 0 files added
```
After the second run every landing file has the same checksum and every table the same row count. The 13, 10, 12 and 9 are the README's counts.

### API
`make api API_PORT=8111`, then `GET /experiments/pricing_button_text/results`:
```
control 5 visitors, 3 conversions, 0.6; try_it_free 4, 3, 0.75; excluded 1
absolute_lift 0.15, z 0.4743, p_value 0.6353, interval -0.4537 .. 0.7537
```
By hand: pooled rate 6/9, z = 0.15 / 0.3162 = 0.4743, p = 0.6353, the same interval.

### Short and early histories
- `ACCOUNTS=20 DAYS=5 AS_OF=2026-10-20`, a history that ends before the sample's first day: 19 files added, `PASS=203`, control 5/3, try_it_free 4/3, 1 excluded.
- `make drop` after an early history still adds its own next day (2026-10-16), not one after the sample's.

### Refusals

| Landing folder holds | Result |
|---|---|
| App event in `exposures`, through `make lake` on a built lake | refused, names the file |
| App event in `conversions` only | refused |
| Empty (0-byte) file | refused |
| Header-only `batch-0002.csv` | refused |
| Header-only `batch-0001.csv` with the generator's bytes, on any day | accepted; no events, and the docs say it can't be told apart |
| Header-only file with the sample's bytes on the same day (11-06) | accepted; no events either |
| Hidden `.batch-0001.csv.tmp` with app rows on 11-01 | accepted, and the hidden file is written over (suggestion 2) |

### Interrupted copy
I stopped the copy at each of its 19 files and ran it again: the folder always equals a full copy, with no `.tmp` left. Stopped after 12 files, then `generate`, then the sample: 13 exposure and 10 conversion rows, none twice.

### Odd values and make run
- `SAMPLE`, `0`, `none`, `sample `, `sample sample`, `a b`: stopped before anything is written. `yes` from the environment too.
- Only spaces counts as empty; ` sample` works as `sample` (make drops leading spaces).
- `EXPERIMENTS=sample` in the environment turns the sample on for `make lake`.
- With `EXPERIMENTS=` on the inner call, as `services.sh` has it, the sample stays off whether the value comes from the outer command line or the environment. Without it, the sample would leak in.

### Breaking the code

| Break | Tests |
|---|---|
| No refusal at all | 4 fail |
| Any header-only batch-0001 accepted | 1 fails |
| Sample files accepted on any day | 1 fails |
| Already landed files not skipped | 3 fail |
| Batch numbers restart at 1 | 1 fails |
| Temporary files left behind | 2 fail |
| Unknown value accepted | 1 fails |
| Sample after `generate` | 1 fails |
| On by default | 1 fails |
| **Only `exposures` checked** | **none fail** |
| Header-only `batch-0002` accepted | none fail |
| Header-only sample files added to days that have a file | none fail |
| File written directly, without the rename | none fail |
| `make run` passes `EXPERIMENTS` on | none fail (the notes say so) |

## Not checked

- ClickHouse here (CI ran its tests), `make run`, and Dagster's sensor picking up the sample.
- The app itself: its repo isn't open to this session, so its file format comes from ADR-0009 and the fixture's README.

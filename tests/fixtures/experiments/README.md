# Experiment fixture

Hand-written landing files for the exp-assignments app's tables (ADR-0009): experiment `pricing_button_text`, nine days, 2026-11-01..09, small enough to work out every number by hand. Used by `tests/test_base_experiments.py` (base, #64) and the `experiment_visitors` tests (#65).

The files are as the app writes them: the app's headers (`event_id,event_time,experiment,variant,visitor_id` and `event_id,event_time,visitor_id,event_name`), `event_time` in UTC as `2026-11-01T10:00:00Z`, one folder per UTC day of `event_time`, and a header-only `batch-0001.csv` for every table and day without rows.

## The sample in `make lake`

`make lake EXPERIMENTS=sample` (`landing.py sample`) delivers this tree into a real landing folder, so a change here changes what users see. A day that already has files gets these as the next batch, without the header-only ones. The command recognises the sample by each file's bytes: after a change here, a lake that holds the old sample is refused until `make lake-reset`.

## How tests use it

`write_experiment_landing_and_load_raw` in `tests/lakes.py` copies this tree into an empty landing folder first, then runs `landing.py fixture` for the revenue fixture (11-01..03), then loads every day into raw. `fixture` writes its header-only app files only into days that have no file of that table yet, and every day here has one, so it adds none: each experiment day's rows come from this folder alone, with no second batch covering the same day. Revenue tables have no files after 11-03, so their days 11-04..09 build empty. Build with `EXPERIMENT_WINDOW` (`--event-time-start 2026-11-01 --event-time-end 2026-11-10`). `build_experiment_lake` (also in `tests/lakes.py`) does all of this and builds only `EXPERIMENT_MODELS`, the models the experiment tests read.

## Data (times UTC)

| Visitor | Exposures | Trials |
|---|---|---|
| v1 | control 11-01 10:00:00; control 11-02 09:00:00 | 11-02 10:00:00 |
| v2 | control 11-01 12:00:00 | none |
| v3 | try_it_free 11-01 09:00:00 | 11-01 08:00:00 (before the exposure); 11-03 09:00:00 |
| v4 | try_it_free 11-02 10:00:00 | none |
| v5 | control 11-02 11:00:00; try_it_free 11-02 12:00:00 (two variants) | none |
| v6 | control 11-03 08:00:00 | 11-09 23:59:59 |
| v7 | control 11-02 13:00:00, landed twice: same `event_id` (`exp_v7_1`) in batch-0001 and batch-0002 of 11-02 | 11-02 13:30:00 |
| v8 | try_it_free 11-04 09:00:00 | 11-04 10:00:00, landed twice: same `event_id` (`conv_v8_1`), two lines of 11-04's batch-0001 |
| v9 | try_it_free 11-03 14:00:00 | 11-03 14:00:00 (the same second) |
| v10 | control 11-01 15:00:00 | 11-08 15:00:00 (exactly 168 hours later) |
| ghost | none | 11-04 11:00:00 (never exposed) |

Event ids are `exp_<visitor>_<n>` and `conv_<visitor>_<n>`; every trial's `event_name` is `trial_started`.

## Counts

| Table | Files | Rows per day (all batches) | raw | base |
|---|---|---|---|---|
| `exposures` | 10: one per day, plus 11-02's batch-0002; header-only 11-05..09 | 11-01 4 (v1, v2, v3, v10); 11-02 6 (v1, v4, v5 x2, v7 x2); 11-03 2 (v6, v9); 11-04 1 (v8) | 13 | 12 (v7's re-send removed) |
| `conversions` | 9: one per day; header-only 11-05..07 | 11-01 1 (v3); 11-02 2 (v1, v7); 11-03 2 (v3, v9); 11-04 3 (v8 x2, ghost); 11-08 1 (v10); 11-09 1 (v6) | 10 | 9 (v8's duplicate removed) |

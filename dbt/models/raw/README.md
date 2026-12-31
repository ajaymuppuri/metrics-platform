# raw

Data exactly as it arrived: same columns and values, no cleaning. dbt never transforms data in this layer.

- Every raw table is loaded from the landing folder by `packages/orchestration/raw_loader.py` (Dagster asset `raw/<table>`, or `make lake`). `RAW_TABLES` there lists each table as `daily` or `full`:
  - **daily** tables land in `data/landing/<table>/event_date=<day>/batch-NNNN.csv`. Loading days replaces them with the rows in all files of those days' folders; any number of days is one DELETE and one INSERT. Daily tables are partitioned by `event_date`.
  - **full** tables (`organizations`, `countries`, `plans`) land in `data/landing/<table>/full/batch-NNNN.csv`. The latest batch is the table; loading replaces the whole table.
- The revenue tables: `fx_rates`, `accounts`, `subscriptions`, `invoice_lines`, `purchases`, `payments`, `refunds`, `credits`, `chargebacks` (daily), `organizations`, `countries`, `plans` (full). Their columns are in ADR-0008. Their files come from the synthetic source (`make generate`, `make drop`, `make undrop`, or the fixture in `tests/fixtures/revenue/`). They're deliberately messy: mixed-case and padded codes, amounts written with a comma, rows sometimes re-sent in a later batch. `base` cleans that up.
- The product tables: `product_events` (`event_id`, `event_time`, `account_id`, `event_type`, `page`, `element`) and `product_changes` (`change_id`, `change_date`, `page`, `org_id`, `description`), both daily, from the synthetic source (ADR-0014).
- The experiment tables: `exposures` (`event_id`, `event_time`, `experiment`, `variant`, `visitor_id`) and `conversions` (`event_id`, `event_time`, `visitor_id`, `event_name`), both daily, by the UTC day of `event_time` (ADR-0009). Their files come from the exp-assignments app, not the generator; a day can get more batches later. `make generate` and `landing.py fixture` write a header-only `batch-0001.csv` of each into every generated day that has no file of that table, so both tables exist (empty) on a fresh history; `make drop` doesn't, and a day the app has written is never touched. The generator's batch numbering, `make undrop` and `make landing` ignore these folders.

## Column contract

| Column | Tables | Value |
|---|---|---|
| every landed column | all | Text, exactly as delivered. An empty cell stays an empty string (not NULL), dates stay text. |
| `event_date` | daily | `DATE`: the day of the folder the file sits in. Rows whose own `event_date` column disagrees are rejected. For chargebacks it is the original payment's date (`payment_date`), not the `status_date`. |
| `_batch` | all | `INTEGER`: the delivery, from the file name (`batch-0002.csv` is 2). |
| `_file` | all | The landing file name each row came from. |

Raw keeps every row, including re-sent ones, so a re-sent invoice line appears twice with different `_batch`. `base` removes duplicates.

Only `base` models read from `raw`.

## Configuration

`raw` tables are built by the loader, not dbt. dbt only declares them as **sources** in `_raw_sources.yml`, so `base` models read them with `source('raw', '<table>')` and lineage shows where they come from.

| Setting | Value | What it does | Why |
|---|---|---|---|
| `sources[].name` | `raw` | The source name used in `source('raw', …)`. | Matches the layer. |
| `sources[].schema` | `raw` | The schema the tables live in. | |
| `tables[].name` | one per raw table | One raw table. | |
| `tables[].config.event_time` | `event_date` (daily tables only) | Tells dbt which column dates each row. | `base` microbatch models then read only the batch's day from this table. Whole tables have no `event_date` and no `event_time`. |

Daily raw tables are created by the loader with `PARTITIONED BY (event_date)`, so each day is its own folder like every other layer.

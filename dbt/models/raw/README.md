# raw

Data exactly as it arrived: same columns and values, no cleaning. dbt never transforms data in this layer.

- Today: `raw.spike_events`, loaded from `dbt/seeds/raw/`. It is deliberately messy (mixed-case plan names, amounts as text, one event sent twice) so you can see what `base` cleans up.
- From roadmap PR 3: Dagster's loader copies each landing date into `raw.<table>` (`raw.invoice_lines`, `raw.refunds`, …). Those tables are declared here as dbt sources, so `base` models read them with `source('raw', '<table>')`.

Only `base` models read from `raw`.

## Configuration

Today `raw` is filled from seeds (CSV files in `dbt/seeds/raw/`). There are no dbt models here: raw is never transformed.

### Folder settings (in `dbt_project.yml`)

| Setting | Value | What it does |
|---|---|---|
| `seeds: … raw: +schema` | `raw` | Seeds in `dbt/seeds/raw/` load into the `raw` schema, e.g. `raw.spike_events`. |

### Seed settings (`dbt/seeds/raw/_raw_seeds.yml`)

| Setting | Value | What it does | Why |
|---|---|---|---|
| `event_time` | `event_date` | Tells dbt which column dates each row. | `base` microbatch models read only the batch's day from this seed. |
| `column_types` | `event_id`, `plan_tier`, `amount_eur`: `varchar`; `event_date`: `date`; `_batch`: `integer` | Fixes each column's type instead of letting dbt guess from the CSV. | Raw keeps values as they arrived, so text stays text (`' Starter'`, `'10.0'`); casting is `base`'s job. `event_date` is a real date because microbatch compares it with timestamps, and text dates would compare wrongly. |

### From roadmap PR 3

Raw tables will be loaded by Dagster, not dbt, and declared here as dbt **sources** (`_raw_sources.yml`), with `event_time` set on each source table for the same reason as above.

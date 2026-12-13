# raw

Data exactly as it arrived: same columns and values, no cleaning. dbt never transforms data in this layer.

- `raw.spike_events` is loaded from the landing folder, `data/landing/spike_events/event_date=<day>/batch-NNNN.csv`, by `packages/orchestration/raw_loader.py` (Dagster asset `raw/spike_events`, or `make lake`). Loading a day replaces it with the rows in all of that day's files.
- The files come from the synthetic source (`make lake`, `make drop`, `make undrop`). They're deliberately messy: mixed-case plan names, amounts written differently, events sometimes re-sent in a later batch. `base` cleans that up.
- Values are kept as text, as delivered. `event_date` comes from the day, `_batch` is the delivery, and `_file` is the landing file each row came from.

Only `base` models read from `raw`.

## Configuration

`raw` tables are built by the loader, not dbt. dbt only declares them as **sources** in `_raw_sources.yml`, so `base` models read them with `source('raw', '<table>')` and lineage shows where they come from.

| Setting | Value | What it does | Why |
|---|---|---|---|
| `sources[].name` | `raw` | The source name used in `source('raw', …)`. | Matches the layer. |
| `sources[].schema` | `raw` | The schema the tables live in. | |
| `tables[].name` | `spike_events` | One raw table. | |
| `tables[].config.event_time` | `event_date` | Tells dbt which column dates each row. | `base` microbatch models then read only the batch's day from this table. |

The raw table itself is created by the loader with `PARTITIONED BY (event_date)`, so each day is its own folder like every other layer.

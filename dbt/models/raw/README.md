# raw

Data exactly as it arrived: same columns and values, no cleaning. dbt never transforms data in this layer.

- Today: `raw.spike_events`, loaded from `dbt/seeds/raw/`. It is deliberately messy (mixed-case plan names, amounts as text, one event sent twice) so you can see what `base` cleans up.
- From roadmap PR 3: Dagster's loader copies each landing date into `raw.<table>` (`raw.invoice_lines`, `raw.refunds`, …). Those tables are declared here as dbt sources, so `base` models read them with `source('raw', '<table>')`.

Only `base` models read from `raw`.

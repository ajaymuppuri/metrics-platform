# base

Cleaned and typed, one row per real-world thing or event. Reads `raw` only.

What happens between `raw` and `base`:
- **Types**: text becomes numbers and dates (`'49.00'` → `49.00` as `decimal(18,2)`).
- **Names and values**: consistent column names; free text normalised (`'Pro'`, `' Starter'` → `pro`, `starter`).
- **Duplicates**: a row that arrived in more than one batch is kept once, from the latest batch.
- **Tests**: unique and non-empty keys, allowed values. Bad data is caught here, before it reaches a metric.

No joins, no aggregation, no business rules: those belong in `core_metrics`.

Today: `base.spike_events` (from `raw.spike_events`).

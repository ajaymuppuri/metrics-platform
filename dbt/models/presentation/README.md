# presentation

Report-ready tables for people to read directly. Reads `core_metrics` only.

What happens between `core_metrics` and `presentation`:
- **Shape for reading**: pivots, running totals, period-over-period comparisons.
- **No new logic**: everything here can be recomputed from `core_metrics`, so it is never a source of truth.

Today: `presentation.spike_daily_revenue`, one row per day with a column per plan tier.

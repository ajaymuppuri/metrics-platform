# core_metrics

The metrics layer: daily rollups that metric definitions sit on. Reads `base` only.

What happens between `base` and `core_metrics`:
- **Business logic**: joins between base tables and rules such as net revenue = gross − discounts − credits − refunds are defined here, once.
- **Aggregation**: one row per day and per dimension the metrics can be sliced by.
- **Metric definitions**: MetricFlow semantic models and metrics live next to these tables (`_spike.yml`).

This layer is the source of truth for numbers: the Metrics API, Claude and ClickHouse read it.

Today: `core_metrics.spike_daily_revenue` (metric `spike_revenue`) and `core_metrics.metricflow_time_spine`.

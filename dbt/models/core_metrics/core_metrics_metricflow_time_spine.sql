{# One row per day, required by MetricFlow to fill and align time. #}
{{ config(materialized='table') }}

select cast(range as date) as date_day
from range(date '{{ var("lake_start_date") }}' - interval 1 year, date '{{ var("lake_start_date") }}' + interval 3 year, interval 1 day)

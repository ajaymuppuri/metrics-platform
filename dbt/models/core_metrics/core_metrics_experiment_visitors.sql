{#
  core_metrics: one row per experiment and visitor (ADR-0009), from base.exposures and
  base.conversions.
  - variant: the only variant the visitor saw; NULL with excluded = true if they saw more than one
  - first_exposure_time / first_exposure_date: the visitor's earliest exposure in the experiment
  - converted: a trial_started with first_exposure_time <= event_time < first_exposure_time + 168 h,
    counted once; converted_time is the earliest such trial. A trial before the exposure doesn't
    count, a later one inside the window does. Trials of visitors never exposed are ignored.
  A whole table, not microbatch: first exposure and the 7-day window cross days. Every build
  reads both base tables in full and starts from scratch, so a rerun gives the same rows.
#}
{{ config(materialized='table') }}

with exposed as (
    select
        experiment,
        visitor_id,
        count(distinct variant) as variants_seen,
        min(variant) as any_variant,
        min(event_time) as first_exposure_time
    from {{ ref('base_exposures') }}
    group by experiment, visitor_id
),

trials as (
    select visitor_id, event_time
    from {{ ref('base_conversions') }}
    where event_name = 'trial_started'
),

attributed as (
    select
        exposed.experiment,
        exposed.visitor_id,
        min(trials.event_time) as converted_time
    from exposed
    inner join trials
        on trials.visitor_id = exposed.visitor_id
        and trials.event_time >= exposed.first_exposure_time
        and trials.event_time < exposed.first_exposure_time + interval 168 hours
    group by exposed.experiment, exposed.visitor_id
)

select
    exposed.experiment,
    exposed.visitor_id,
    case when exposed.variants_seen = 1 then exposed.any_variant end as variant,
    exposed.variants_seen > 1 as excluded,
    exposed.first_exposure_time,
    exposed.first_exposure_time::date as first_exposure_date,
    attributed.converted_time is not null as converted,
    attributed.converted_time
from exposed
left join attributed
    on attributed.experiment = exposed.experiment
    and attributed.visitor_id = exposed.visitor_id

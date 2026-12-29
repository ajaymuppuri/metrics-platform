{#
  on-run-end hook: adds one row per data test of this run to checks.test_results (ADR-0013), so
  that the lake itself says whether its tables passed. Only tests declared on a model: one on a
  source, or a single SQL file under tests/, belongs to no table that dbt builds. Runs in every dbt build, also Dagster's.
#}
{% macro record_test_results(results) %}
{% set tests = results | selectattr('node.resource_type', 'equalto', 'test') | selectattr('node.attached_node') | list %}
{% if execute and tests %}
{% set args = invocation_args_dict %}
create schema if not exists {{ target.database }}.checks;
create table if not exists {{ target.database }}.checks.test_results (
    run_id varchar, run_at timestamp, table_name varchar, check_name varchar,
    from_day date, before_day date, status varchar, failures bigint
);
insert into {{ target.database }}.checks.test_results values
{%- for result in tests %}
{%- set table = graph.nodes[result.node.attached_node] %}
{%- set days = result.node.config.meta.get('only_built_days') %}
    (
        '{{ invocation_id }}', '{{ run_started_at.strftime("%Y-%m-%d %H:%M:%S.%f") }}',
        '{{ table.schema }}.{{ table.alias }}', '{{ result.node.name | replace("'", "''") }}',
        {{ "'%s'" % (args.event_time_start | string)[:10] if days and args.event_time_start else 'null' }},
        {{ "'%s'" % (args.event_time_end | string)[:10] if days and args.event_time_end else 'null' }},
        '{{ result.status }}', {{ result.failures if result.failures is not none else 'null' }}
    ){{ ',' if not loop.last }}
{%- endfor %}
{% endif %}
{% endmacro %}

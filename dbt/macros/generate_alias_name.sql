{#
  Naming rule: the schema is the layer, the table is the entity.
  Model files are prefixed with their layer so model names stay unique
  (base_invoice_lines, core_metrics_daily_revenue, presentation_daily_revenue),
  and this macro strips that prefix from the table name:
    base_invoice_lines          -> base.invoice_lines
    core_metrics_daily_revenue  -> core_metrics.daily_revenue
  An explicit alias in a model's config still wins.
#}
{% macro generate_alias_name(custom_alias_name=none, node=none) -%}
    {%- set schema = node.config.schema -%}
    {%- if custom_alias_name -%}
        {{ custom_alias_name | trim }}
    {%- elif schema and node.name.startswith(schema ~ '_') -%}
        {{ node.name[(schema | length) + 1:] }}
    {%- else -%}
        {{ node.name }}
    {%- endif -%}
{%- endmacro %}

{#
  Generic test: no two rows share the same values in all of the given columns.
  Use it where the key has more than one column, e.g. (chargeback_id, status).
#}
{% test unique_combination(model, columns) %}

select {{ columns | join(', ') }}, count(*) as rows_with_key
from {{ model }}
group by {{ columns | join(', ') }}
having count(*) > 1

{% endtest %}

{#
  core_metrics: one row per release of the product, with the business unit that got it (ADR-0014).
  A whole table: there are few releases, and each build starts from scratch.
#}
select
    c.change_id,
    c.event_date,
    c.page,
    coalesce(c.org_id, 'all') as org_id,
    case when c.org_id is null then 'all' else o.name end as org_name,
    c.description
from {{ ref('base_product_changes') }} as c
left join {{ ref('base_organizations') }} as o on o.org_id = c.org_id

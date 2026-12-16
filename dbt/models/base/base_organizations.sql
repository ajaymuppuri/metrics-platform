{#
  base: parent and business units, one row per org. Whole table (the latest batch is the table).
  - names: currency and country codes upper-cased and trimmed; a missing parent or country is NULL
#}
select
    trim(org_id) as org_id,
    trim(name) as name,
    nullif(trim(parent_org_id), '') as parent_org_id,
    nullif(upper(trim(entity_country)), '') as entity_country,
    upper(trim(currency)) as currency
from {{ source('raw', 'organizations') }}

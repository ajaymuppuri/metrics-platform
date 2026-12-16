{#
  base: country to region, one row per country. Whole table (the latest batch is the table).
#}
select
    upper(trim(country_code)) as country_code,
    trim(name) as name,
    trim(region) as region
from {{ source('raw', 'countries') }}

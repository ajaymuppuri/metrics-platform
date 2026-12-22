"""The teams that can own a metric or a model (ADR-0010). Dummy teams for now.

dbt needs the same list: `groups` in `dbt/models/_teams.yml`. dbt can't read this file, so
`tests/test_teams.py` fails if the two differ. Change both together.
"""

from __future__ import annotations

from enum import StrEnum


class Team(StrEnum):
    FINANCE = "finance"
    GROWTH = "growth"
    PRODUCT = "product"
    SALES = "sales"

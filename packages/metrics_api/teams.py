"""The teams that can own a metric or a model (ADR-0010).

The only list is dbt's: `groups` in `dbt/models/_teams.yml`. `Team` is built from that file
when this module is imported, so a new team needs no change here. The API's docs list it after a
restart; its responses pass on whatever owner dbt has.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

import yaml

TEAMS_FILE = Path(__file__).resolve().parents[2] / "dbt" / "models" / "_teams.yml"


def load_teams(path: Path = TEAMS_FILE) -> list[str]:
    """The names of the dbt groups in a YAML file, in the file's order."""
    groups = (yaml.safe_load(path.read_text()) or {}).get("groups")
    if not groups:
        raise ValueError(f"{path} declares no teams: it needs a `groups` list")
    return [group["name"] for group in groups]


Team = StrEnum("Team", {name.upper(): name for name in load_teams()})

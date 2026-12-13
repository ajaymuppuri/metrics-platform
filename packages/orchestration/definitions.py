"""Dagster code location for the metrics platform.

What's here today: every dbt seed and model as a Dagster asset, so the UI shows the
lineage from raw to presentation and can materialize days on demand.

- Asset keys follow the lake's naming: [layer, table], e.g. base/spike_events.
  Assets are grouped by layer.
- Event tables (dbt microbatch models) are partitioned by day from lake_start_date.
  Materializing a day runs dbt with --event-time-start/--event-time-end for that day;
  a range runs as one dbt invocation (single-run backfill), and dbt loops the days.
- Seeds and the time spine are unpartitioned: they're rebuilt whole.
- dbt tests appear as asset checks.
- Every lake write uses the "lake_writer" pool, limited to 1 in dagster.yaml:
  the SQLite DuckLake catalog allows one writer at a time (DESIGN.md §5).

Not here yet (roadmap PR 3): the landing sensor, raw loading from files,
automation conditions and the daily schedule. Nothing runs on its own.
"""

# No `from __future__ import annotations`: Dagster inspects the `context` type hint at load time.
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from dagster import (
    AssetExecutionContext,
    AssetKey,
    BackfillPolicy,
    DailyPartitionsDefinition,
    Definitions,
)
from dagster_dbt import DagsterDbtTranslator, DbtCliResource, DbtProject, dbt_assets

ROOT = Path(__file__).resolve().parents[2]
DBT_DIR = ROOT / "dbt"

# dbt reads the lake location from METRICS_DATA_DIR; the Makefile sets it, this is the fallback.
os.environ.setdefault("METRICS_DATA_DIR", str(ROOT / "data"))
# Use the dbt from this Python's environment (.venv), even when the venv isn't activated.
os.environ["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"

LAKE_WRITER_POOL = "lake_writer"
LAKE_START_DATE = yaml.safe_load((DBT_DIR / "dbt_project.yml").read_text())["vars"][
    "lake_start_date"
]

# Event tables: one partition per day, matching dbt's microbatch batch_size='day'.
daily_partitions = DailyPartitionsDefinition(start_date=LAKE_START_DATE)

# Microbatch models are the partitioned ones; everything else (seeds, time spine) is rebuilt whole.
PARTITIONED = "config.incremental_strategy:microbatch"

dbt_project = DbtProject(project_dir=DBT_DIR, profiles_dir=DBT_DIR)
dbt_project.prepare_if_dev()  # `dagster dev`: re-parse dbt on every reload
if not dbt_project.manifest_path.exists():
    dbt_project.preparer.prepare(dbt_project)  # other entry points (tests, CLI): parse once


class LayerTranslator(DagsterDbtTranslator):
    """Name and group assets the way the lake names tables: layer/table."""

    def get_asset_key(self, dbt_resource_props: Mapping[str, Any]) -> AssetKey:
        schema = dbt_resource_props.get("schema")
        alias = dbt_resource_props.get("alias") or dbt_resource_props["name"]
        if dbt_resource_props["resource_type"] in {"model", "seed", "snapshot"} and schema:
            return AssetKey([schema, alias])
        return super().get_asset_key(dbt_resource_props)

    def get_group_name(self, dbt_resource_props: Mapping[str, Any]) -> str | None:
        return dbt_resource_props.get("schema") or super().get_group_name(dbt_resource_props)


translator = LayerTranslator()


@dbt_assets(
    manifest=dbt_project.manifest_path,
    select=PARTITIONED,
    partitions_def=daily_partitions,
    backfill_policy=BackfillPolicy.single_run(),
    dagster_dbt_translator=translator,
    pool=LAKE_WRITER_POOL,
    name="dbt_daily_tables",
)
def dbt_daily_tables(context: AssetExecutionContext, dbt: DbtCliResource):
    """Microbatch models: rebuild exactly the selected days (end is exclusive)."""
    window = context.partition_time_window
    args = [
        "build",
        "--event-time-start",
        window.start.strftime("%Y-%m-%d"),
        "--event-time-end",
        window.end.strftime("%Y-%m-%d"),
    ]
    yield from dbt.cli(args, context=context).stream()


@dbt_assets(
    manifest=dbt_project.manifest_path,
    exclude=PARTITIONED,
    dagster_dbt_translator=translator,
    pool=LAKE_WRITER_POOL,
    name="dbt_whole_tables",
)
def dbt_whole_tables(context: AssetExecutionContext, dbt: DbtCliResource):
    """Seeds and other unpartitioned models: rebuilt whole."""
    yield from dbt.cli(["build"], context=context).stream()


defs = Definitions(
    assets=[dbt_daily_tables, dbt_whole_tables],
    resources={"dbt": DbtCliResource(project_dir=dbt_project, profiles_dir=DBT_DIR)},
)

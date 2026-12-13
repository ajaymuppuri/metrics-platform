"""Dagster code location for the metrics platform.

- Asset keys follow the lake's naming: [layer, table], e.g. base/spike_events.
  Assets are grouped by layer.
- raw/spike_events is loaded from the landing folder (data/landing/spike_events/,
  written by `make drop`) by raw_loader.load_day(): one day is replaced by the rows
  in all of that day's files.
- Event tables are partitioned by day from lake_start_date up to today. The dbt
  microbatch models run dbt with --event-time-start/--event-time-end for the day;
  a range runs as one dbt invocation (single-run backfill).
- The time spine is unpartitioned and rebuilt whole.
- dbt tests appear as asset checks.
- Every lake write uses the "lake_writer" pool, limited to 1 in dagster.yaml:
  the SQLite DuckLake catalog allows one writer at a time (DESIGN.md §5).
- Nothing runs on its own yet: the landing sensor and automatic refresh come next.
"""

# No `from __future__ import annotations`: Dagster inspects the `context` type hint at load time.
import os
import sys
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from dagster import (
    AssetExecutionContext,
    AssetKey,
    BackfillPolicy,
    DailyPartitionsDefinition,
    Definitions,
    MaterializeResult,
    asset,
)
from dagster_dbt import DagsterDbtTranslator, DbtCliResource, DbtProject, dbt_assets

ROOT = Path(__file__).resolve().parents[2]
DBT_DIR = ROOT / "dbt"

# dbt reads the lake location from METRICS_DATA_DIR; the Makefile sets it, this is the fallback.
os.environ.setdefault("METRICS_DATA_DIR", str(ROOT / "data"))
# Use the dbt from this Python's environment (.venv), even when the venv isn't activated.
os.environ["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"

# Sibling modules (raw_loader) live next to this file; `dagster dev -f` doesn't add it to the path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import raw_loader

LAKE_WRITER_POOL = "lake_writer"
RAW_SPIKE_EVENTS = AssetKey(["raw", "spike_events"])
LAKE_START_DATE = yaml.safe_load((DBT_DIR / "dbt_project.yml").read_text())["vars"][
    "lake_start_date"
]

# Event tables: one partition per day, matching dbt's microbatch batch_size='day'.
# end_offset=1 includes today, so a batch for today has a partition to land in.
daily_partitions = DailyPartitionsDefinition(start_date=LAKE_START_DATE, end_offset=1)

# Microbatch models are the partitioned ones; everything else (the time spine) is rebuilt whole.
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


@asset(
    key=RAW_SPIKE_EVENTS,
    group_name="raw",
    partitions_def=daily_partitions,
    backfill_policy=BackfillPolicy.single_run(),
    pool=LAKE_WRITER_POOL,
    kinds={"duckdb"},
    description="Spike events as delivered: each day reloaded from all files in data/landing/spike_events/event_date=<day>/.",
)
def raw_spike_events(context: AssetExecutionContext) -> MaterializeResult:
    """Load one day, or every day of a range (single-run backfill)."""
    loaded = {}
    for key in context.partition_keys:
        result = raw_loader.load_day(date.fromisoformat(key))
        loaded[key] = result["rows"]
        context.log.info(
            f"raw.spike_events {key}: {result['rows']} rows from {len(result['files'])} file(s)"
        )
    return MaterializeResult(
        metadata={"days": len(loaded), "rows": sum(loaded.values()), "rows_per_day": loaded}
    )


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
    """Unpartitioned models (the time spine): rebuilt whole."""
    yield from dbt.cli(["build"], context=context).stream()


defs = Definitions(
    assets=[raw_spike_events, dbt_daily_tables, dbt_whole_tables],
    resources={"dbt": DbtCliResource(project_dir=dbt_project, profiles_dir=DBT_DIR)},
)

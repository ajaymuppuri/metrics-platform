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
- landing_sensor (on by default, every SENSOR_INTERVAL seconds) reloads raw/spike_events
  for every day whose landing files were added, changed or deleted.
- automation (on by default, same interval): when a day of an upstream table changes,
  the same day of base, core_metrics and presentation is rebuilt, layer by layer.
- ClickHouse (only when CLICKHOUSE_ENABLED=1, which `make run` sets unless CLICKHOUSE=0):
  every daily core_metrics table gets clickhouse/core_metrics/<table>, which copies the
  same day into ClickHouse after the lake rebuilds it (clickhouse_sink.py), and a
  matches_lake check. These read the lake, so they use the "clickhouse_writer" pool
  instead of "lake_writer" (DESIGN.md §7a).
"""

# No `from __future__ import annotations`: Dagster inspects the `context` type hint at load time.
import hashlib
import json
import os
import sys
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from dagster import (
    AssetCheckResult,
    AssetCheckSpec,
    AssetExecutionContext,
    AssetKey,
    AssetSelection,
    AutomationCondition,
    AutomationConditionSensorDefinition,
    BackfillPolicy,
    DailyPartitionsDefinition,
    DefaultSensorStatus,
    Definitions,
    MaterializeResult,
    RunRequest,
    SensorEvaluationContext,
    SensorResult,
    asset,
    sensor,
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
import clickhouse_sink
import raw_loader

LAKE_WRITER_POOL = "lake_writer"
# One ClickHouse copy at a time: copies of a table share its staging table.
# dagster.yaml's pools.default_limit (1) applies.
CLICKHOUSE_POOL = "clickhouse_writer"
CLICKHOUSE_ENABLED = os.environ.get("CLICKHOUSE_ENABLED") == "1"
# How often sensors check for changes, in seconds. `make run` passes SENSOR_INTERVAL (default 5).
SENSOR_INTERVAL = int(os.environ.get("SENSOR_INTERVAL", "5"))
RAW_SPIKE_EVENTS = AssetKey(["raw", "spike_events"])
LAKE_START_DATE = yaml.safe_load((DBT_DIR / "dbt_project.yml").read_text())["vars"][
    "lake_start_date"
]

# Event tables: one partition per day, matching dbt's microbatch batch_size='day'.
# end_offset=1 includes today, so a batch for today has a partition to land in.
daily_partitions = DailyPartitionsDefinition(start_date=LAKE_START_DATE, end_offset=1)

# Microbatch models are the partitioned ones; everything else (the time spine) is rebuilt whole.
PARTITIONED = "config.incremental_strategy:microbatch"

# Dagster's eager() only acts on the latest partition (today). Late rows land in earlier days,
# so drop that limit: any day whose upstream day was updated is rebuilt, once its upstream
# days exist and nothing upstream is still running.
REFRESH_CHANGED_DAYS = (
    AutomationCondition.eager()
    .without(AutomationCondition.in_latest_time_window())
    .with_label("eager_any_day")
)

dbt_project = DbtProject(project_dir=DBT_DIR, profiles_dir=DBT_DIR)


def dbt_manifest_is_stale() -> bool:
    """True if the manifest is missing or any dbt project file changed after it was written."""
    manifest = dbt_project.manifest_path
    if not manifest.exists():
        return True
    built = manifest.stat().st_mtime
    project_files = [DBT_DIR / "dbt_project.yml", DBT_DIR / "profiles.yml"]
    project_files += [p for folder in ("models", "macros") for p in (DBT_DIR / folder).rglob("*")]
    return any(p.is_file() and p.stat().st_mtime > built for p in project_files)


# Parse dbt only when something changed. Every run under `dagster dev` re-imports this file,
# and an unconditional re-parse (prepare_if_dev) added ~6 s to each run.
if dbt_manifest_is_stale():
    dbt_project.preparer.prepare(dbt_project)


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

    def get_automation_condition(
        self, dbt_resource_props: Mapping[str, Any]
    ) -> AutomationCondition | None:
        """Daily tables rebuild a day as soon as an upstream table changes for that day."""
        if dbt_resource_props.get("config", {}).get("incremental_strategy") == "microbatch":
            return REFRESH_CHANGED_DAYS
        return None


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


def landing_fingerprints() -> dict[str, str]:
    """Per landed day: a fingerprint of its files (name, size, modified time)."""
    root = raw_loader.data_dir() / "landing" / raw_loader.TABLE
    days: dict[str, list[str]] = {}
    for path in sorted(root.glob("event_date=*/batch-*.csv")):
        stat = path.stat()
        days.setdefault(path.parent.name.split("=")[1], []).append(
            f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}"
        )
    return {
        day: hashlib.sha1("|".join(files).encode()).hexdigest()[:12] for day, files in days.items()
    }


@sensor(
    name="landing_sensor",
    asset_selection=[RAW_SPIKE_EVENTS],
    minimum_interval_seconds=SENSOR_INTERVAL,
    default_status=DefaultSensorStatus.RUNNING,
    description="Reloads raw/spike_events for every day whose landing files were added, changed or deleted.",
)
def landing_sensor(context: SensorEvaluationContext) -> SensorResult:
    previous: dict[str, str] = json.loads(context.cursor) if context.cursor else {}
    current = landing_fingerprints()
    changed = sorted(
        day for day in previous.keys() | current.keys() if previous.get(day) != current.get(day)
    )

    known = set(daily_partitions.get_partition_keys())
    requests = [
        RunRequest(
            partition_key=day,
            asset_selection=[RAW_SPIKE_EVENTS],
            # Key on the change (before -> after), not the new state: after `make undrop` a day
            # returns to an earlier state, and Dagster never launches the same run_key twice.
            run_key=f"{day}:{previous.get(day, 'new')}->{current.get(day, 'emptied')}",
            tags={"landing/day": day},
        )
        for day in changed
        if day in known
    ]
    outside = [day for day in changed if day not in known]
    if outside:
        context.log.warning(
            f"Ignoring landing days outside {LAKE_START_DATE}..today: {', '.join(outside)}"
        )
    return SensorResult(
        run_requests=requests,
        cursor=json.dumps(current, sort_keys=True),
        skip_reason=None if requests else "No landing files changed",
    )


# Evaluates the automation conditions on the daily dbt tables. Dagster's built-in sensor for
# this starts stopped, so define one that's on by default and uses the same interval.
automation_sensor = AutomationConditionSensorDefinition(
    "automation",
    target=AssetSelection.all(),
    default_status=DefaultSensorStatus.RUNNING,
    minimum_interval_seconds=SENSOR_INTERVAL,
    description="Rebuilds a day in base, core_metrics and presentation when its upstream day changes.",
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


def clickhouse_copy(table: str):
    """clickhouse/core_metrics/<table>: the lake's days of core_metrics.<table>, copied."""
    key = AssetKey(["clickhouse", clickhouse_sink.LAYER, table])

    @asset(
        key=key,
        deps=[AssetKey([clickhouse_sink.LAYER, table])],
        group_name="clickhouse",
        partitions_def=daily_partitions,
        backfill_policy=BackfillPolicy.single_run(),
        automation_condition=REFRESH_CHANGED_DAYS,
        pool=CLICKHOUSE_POOL,
        kinds={"clickhouse", "duckdb"},
        check_specs=[
            AssetCheckSpec(
                "matches_lake",
                asset=key,
                description="Per day: same columns, row count and numeric sums as the lake.",
            )
        ],
        description=f"core_metrics.{table} copied into ClickHouse, one day at a time.",
    )
    def copy(context: AssetExecutionContext) -> MaterializeResult:
        ch = clickhouse_sink.client()
        rows, problems = {}, []
        for partition in context.partition_keys:
            day = date.fromisoformat(partition)
            rows[partition] = clickhouse_sink.copy_day(ch, table, day)
            problems += clickhouse_sink.check_day(ch, table, day)
        context.log.info(f"{clickhouse_sink.database()}.{table}: {rows}")
        for problem in problems:
            context.log.warning(problem)
        return MaterializeResult(
            metadata={"days": len(rows), "rows": sum(rows.values()), "rows_per_day": rows},
            check_results=[
                AssetCheckResult(
                    check_name="matches_lake",
                    passed=not problems,
                    metadata={"days_checked": len(rows), "problems": problems[:20]},
                )
            ],
        )

    return copy


def clickhouse_assets() -> list:
    manifest = json.loads(Path(dbt_project.manifest_path).read_text())
    return [clickhouse_copy(table) for table in clickhouse_sink.tables_from_manifest(manifest)]


defs = Definitions(
    assets=[raw_spike_events, dbt_daily_tables, dbt_whole_tables]
    + (clickhouse_assets() if CLICKHOUSE_ENABLED else []),
    sensors=[landing_sensor, automation_sensor],
    resources={"dbt": DbtCliResource(project_dir=dbt_project, profiles_dir=DBT_DIR)},
)

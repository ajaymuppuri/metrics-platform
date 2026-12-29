"""Dagster code location for the metrics platform.

- Asset keys follow the lake's naming: [layer, table], e.g. base/invoice_lines.
  Assets are grouped by layer.
- raw/<table> for every table in raw_loader.RAW_TABLES is loaded from the landing folder
  (data/landing/<table>/): daily tables are partitioned by day and replace the selected days
  with the rows in all of those days' files (a range is one load); whole tables
  (organizations, countries, plans) are unpartitioned and replaced from their latest batch.
- Event tables are partitioned by day from lake_start_date up to today. The dbt
  microbatch models run dbt with --event-time-start/--event-time-end for the day;
  a range runs as one dbt invocation (single-run backfill).
- The time spine is unpartitioned and rebuilt whole.
- dbt tests appear as asset checks.
- Every lake write uses the "lake_writer" pool, limited to 1 in dagster.yaml:
  the SQLite DuckLake catalog allows one writer at a time (DESIGN.md §5).
- landing_sensor (on by default, every SENSOR_INTERVAL seconds) reloads the raw tables whose
  landing files were added, changed or deleted: one run per table and contiguous range of
  changed days, and one run for a changed whole table. The first tick (no cursor) requests only
  what raw does not hold yet.
- automation (on by default, same interval): when a day of an upstream table changes,
  the same day of base, core_metrics and presentation is rebuilt, layer by layer.
  Whole dbt tables (base.accounts, base.organizations, ...) are rebuilt when any day of their
  raw source changes. Daily tables ignore the updates of whole tables (a new account must not
  rebuild every day) but wait for a whole-table rebuild that is requested or running.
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
from datetime import date, timedelta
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
    DagsterInstance,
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
# days exist and nothing upstream is still running. This is eager() written out, so that the
# updates of whole tables can be ignored (REFRESH_CHANGED_DAYS, built once the manifest is read).


def refresh_changed_days(whole_tables: AssetSelection) -> AutomationCondition:
    """Daily tables: rebuild a day when an upstream day changed.

    The update of a whole table (a new account) doesn't trigger a rebuild: it would mean every
    day. A change to existing rows of a whole table needs a full rebuild (make lake, or a
    backfill). But a day waits while a whole table is being rebuilt or has just been requested,
    so it never reads a table that is about to change. "Being rebuilt" includes the whole
    table's own raw source still loading: the landing sensor starts raw days as separate runs,
    so the whole table's raw can finish after the day's own raw.

    A day also waits while the source of one of its daily tables is still loading or being
    built: two raw tables that change on the same day load in two runs, and core_metrics needs
    both, or it is built halfway and net_revenue_matches_raw fails (ADR-0012).
    """
    return (
        (
            AutomationCondition.newly_missing()
            | AutomationCondition.any_deps_updated().ignore(whole_tables)
        ).since_last_handled()
        & ~AutomationCondition.any_deps_missing()
        & ~AutomationCondition.any_deps_in_progress()
        & ~AutomationCondition.any_deps_match(
            AutomationCondition.any_deps_updated().since(AutomationCondition.newly_updated())
            | AutomationCondition.any_deps_in_progress()
        ).allow(whole_tables)
        & ~AutomationCondition.any_deps_match(AutomationCondition.any_deps_in_progress())
        & ~AutomationCondition.in_progress()
    ).with_label("eager_any_day")


# Whole tables: rebuilt when any day of the raw source changes. eager() would wait for every
# partition of a daily raw parent, and today's never has landing files, so it would never fire:
# no "missing parents" check here.
REFRESH_WHOLE_TABLE = (
    AutomationCondition.any_deps_updated().since_last_handled()
    & ~AutomationCondition.any_deps_in_progress()
    & ~AutomationCondition.in_progress()
).with_label("any_dep_updated")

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


def whole_table_keys() -> list[AssetKey]:
    """Asset keys of the dbt models that aren't microbatch (base.accounts, the time spine, ...)."""
    manifest = json.loads(Path(dbt_project.manifest_path).read_text())
    return [
        LayerTranslator().get_asset_key(node)
        for node in manifest["nodes"].values()
        if node["resource_type"] == "model"
        and node["config"].get("incremental_strategy") != "microbatch"
    ]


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
        """Daily tables rebuild a day as soon as an upstream table changes for that day; whole
        tables rebuild when their upstream changes."""
        if dbt_resource_props.get("config", {}).get("incremental_strategy") == "microbatch":
            return REFRESH_CHANGED_DAYS
        return REFRESH_WHOLE_TABLE


translator = LayerTranslator()
WHOLE_TABLES = AssetSelection.assets(*whole_table_keys())
REFRESH_CHANGED_DAYS = refresh_changed_days(WHOLE_TABLES)


def raw_key(table: str) -> AssetKey:
    return AssetKey(["raw", table])


def raw_asset(table: str, kind: str):
    """raw/<table>: a daily table's selected days (or a whole range), or a whole table, reloaded."""
    daily = kind == "daily"
    folder = "event_date=<day>" if daily else "full"

    @asset(
        key=raw_key(table),
        group_name="raw",
        partitions_def=daily_partitions if daily else None,
        backfill_policy=BackfillPolicy.single_run() if daily else None,
        pool=LAKE_WRITER_POOL,
        kinds={"duckdb"},
        description=f"{table} as delivered, reloaded from all files in data/landing/{table}/{folder}/.",
    )
    def raw_table(context: AssetExecutionContext) -> MaterializeResult:
        if daily:
            days = [date.fromisoformat(key) for key in context.partition_keys]
            result = raw_loader.load_days(table, days)
        else:
            result = raw_loader.load_full(table)
        context.log.info(raw_loader.describe(table, f"{len(result['files'])} file(s)", result))
        return MaterializeResult(metadata={"rows": result["rows"], "files": result["files"]})

    return raw_table


raw_assets = [raw_asset(table, kind) for table, kind in raw_loader.RAW_TABLES.items()]


def landing_fingerprints() -> dict[str, str]:
    """Per table and landed folder ("<table>/<day>" or "<table>/full"): a fingerprint of its
    files (name, size, modified time)."""
    root = raw_loader.data_dir() / "landing"
    folders: dict[str, list[str]] = {}
    for table in raw_loader.RAW_TABLES:
        for path in sorted((root / table).glob("*/batch-*.csv")):
            stat = path.stat()
            folder = path.parent.name.removeprefix("event_date=")
            folders.setdefault(f"{table}/{folder}", []).append(
                f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}"
            )
    return {
        key: hashlib.sha1("|".join(files).encode()).hexdigest()[:12]
        for key, files in folders.items()
    }


def unloaded_folders(instance: DagsterInstance) -> set[str]:
    """The landed folders whose files differ from what raw holds, as `landing_fingerprints()`
    keys. A whole table is compared on its latest batch: the only one the loader reads. A
    header-only file of a daily table has no row to carry its `_file` into raw, so it counts as
    loaded only if Dagster already has that day materialized for `raw/<table>`; otherwise it is
    requested. A table with nothing in raw is requested in full."""
    root = raw_loader.data_dir() / "landing"
    loaded = raw_loader.loaded_files()
    landed: dict[str, set[str]] = {}
    for table, kind in raw_loader.RAW_TABLES.items():
        done = instance.get_materialized_partitions(raw_key(table)) if kind == "daily" else set()
        for path in (root / table).glob("*/batch-*.csv"):
            day = path.parent.name.removeprefix("event_date=")
            if kind == "daily" and day in done and not raw_loader.has_rows(path):
                continue
            landed.setdefault(f"{table}/{day}", set()).add(path.name)
        if kind == "full" and f"{table}/full" in landed:
            landed[f"{table}/full"] = {max(landed[f"{table}/full"])}
    return {
        key for key in loaded.keys() | landed.keys() if landed.get(key, set()) != loaded.get(key)
    }


def contiguous_ranges(days: list[date]) -> list[tuple[date, date]]:
    """Sorted days grouped into runs of consecutive days: (first, last) for each."""
    ranges: list[tuple[date, date]] = []
    for day in days:
        if ranges and day - ranges[-1][1] == timedelta(days=1):
            ranges[-1] = (ranges[-1][0], day)
        else:
            ranges.append((day, day))
    return ranges


@sensor(
    name="landing_sensor",
    asset_selection=[raw_key(table) for table in raw_loader.RAW_TABLES],
    minimum_interval_seconds=SENSOR_INTERVAL,
    default_status=DefaultSensorStatus.RUNNING,
    description=(
        "Reloads raw/<table> for landing files that were added, changed or deleted (on the first "
        "tick: not yet in raw): one run per table and range of consecutive days, one run for a "
        "changed whole table."
    ),
)
def landing_sensor(context: SensorEvaluationContext) -> SensorResult:
    previous: dict[str, str] = json.loads(context.cursor) if context.cursor else {}
    current = landing_fingerprints()
    if context.cursor:
        changed = sorted(
            key for key in previous.keys() | current.keys() if previous.get(key) != current.get(key)
        )
    else:  # first tick: only what raw doesn't already hold (`make run` builds the lake first)
        changed = sorted(unloaded_folders(context.instance))

    def change(key: str) -> str:
        # Key on the change (before -> after), not the new state: after `make undrop` a day
        # returns to an earlier state, and Dagster never launches the same run_key twice.
        return f"{key}:{previous.get(key, 'new')}->{current.get(key, 'emptied')}"

    known = set(daily_partitions.get_partition_keys())
    requests, outside = [], []
    for table, kind in raw_loader.RAW_TABLES.items():
        keys = [k for k in changed if k.split("/")[0] == table]
        if kind == "full":
            if keys:
                requests.append(
                    RunRequest(
                        asset_selection=[raw_key(table)],
                        run_key="|".join(change(k) for k in keys),
                        tags={"landing/table": table},
                    )
                )
            continue
        days = [k.split("/")[1] for k in keys]
        outside += [f"{table} {day}" for day in days if day not in known]
        in_range = sorted(date.fromisoformat(day) for day in days if day in known)
        for first, last in contiguous_ranges(in_range):
            span = [k for k in keys if first.isoformat() <= k.split("/")[1] <= last.isoformat()]
            digest = hashlib.sha1("|".join(change(k) for k in span).encode()).hexdigest()[:12]
            requests.append(
                RunRequest(
                    asset_selection=[raw_key(table)],
                    run_key=f"{table}:{first}..{last}:{digest}",
                    tags={
                        "dagster/asset_partition_range_start": first.isoformat(),
                        "dagster/asset_partition_range_end": last.isoformat(),
                        "landing/table": table,
                    },
                )
            )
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
    """Unpartitioned models (base dimension tables, the time spine): rebuilt whole."""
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
    assets=[*raw_assets, dbt_daily_tables, dbt_whole_tables]
    + (clickhouse_assets() if CLICKHOUSE_ENABLED else []),
    sensors=[landing_sensor, automation_sensor],
    resources={"dbt": DbtCliResource(project_dir=dbt_project, profiles_dir=DBT_DIR)},
)

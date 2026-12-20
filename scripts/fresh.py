"""Helpers for `make run` with FRESH=1 (scripts/services.sh calls them).

    python scripts/fresh.py wipe       delete the derived data: landing files, lake, catalog, Dagster history
    python scripts/fresh.py drop-clickhouse   drop the ClickHouse database (CLICKHOUSE_DATABASE, default core_metrics)
    python scripts/fresh.py record-build [--clickhouse]
                                       tell Dagster what the build made (see record_build)
    python scripts/fresh.py summary    print the Data line: accounts, days, latest day, NR of the last full month

`wipe` leaves everything that isn't derived: installed tools (.venv, DuckDB extensions,
data/clickhouse), logs, dbt output, and Dagster's instance settings (dagster.yaml).
The data folder is METRICS_DATA_DIR (default: data/).
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEEP_IN_DAGSTER_HOME = {"dagster.yaml"}


def data_dir() -> Path:
    return Path(os.environ.get("METRICS_DATA_DIR", ROOT / "data"))


def derived_paths(data: Path) -> list[Path]:
    """What a fresh start deletes: the lake, and the Dagster state that describes it.

    Dagster's run history, schedules and sensor cursors refer to data that's about to
    disappear, so everything in dagster_home goes except its instance settings.
    """
    paths = [data / "landing", data / "lake", *sorted(data.glob("catalog.sqlite*"))]
    home = data / "dagster_home"
    if home.is_dir():
        paths += [p for p in sorted(home.iterdir()) if p.name not in KEEP_IN_DAGSTER_HOME]
    return [p for p in paths if p.exists() or p.is_symlink()]


def wipe(data: Path) -> list[Path]:
    """Delete the derived data under `data`; returns what was deleted."""
    paths = derived_paths(data)
    for path in paths:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    return paths


def last_full_month(as_of: date) -> tuple[date, date]:
    """First and last day of the latest month that has ended by `as_of` (inclusive)."""
    end = (
        as_of if (as_of + timedelta(days=1)).day == 1 else as_of.replace(day=1) - timedelta(days=1)
    )
    return end.replace(day=1), end


def record_build(defs, instance, clickhouse: bool = False) -> int:
    """Record, without runs, that the assets of a build made outside Dagster exist.

    `make run` builds the lake before Dagster starts, so Dagster's history (wiped with the
    old data) holds no materializations; the automation conditions would treat every asset as
    missing and never rebuild a day. This records each asset the build produced: every landed
    day of a daily asset (a raw table: its own landed days), once for an unpartitioned one.
    With `clickhouse`, records the clickhouse/* copies instead (after `load-all`).
    Returns the number of events recorded.
    """
    from dagster import AssetMaterialization

    sys.path.insert(0, str(ROOT / "packages" / "orchestration"))
    import raw_loader

    landed = {
        table: {d.isoformat() for d in raw_loader.landed_days(table)}
        for table in raw_loader.RAW_TABLES
    }
    # dbt's daily assets: the generator's days (the build covers them), not days that only
    # another writer, such as the exp-assignments app, has landed.
    every_day = set().union(*(landed[t] for t in generator_tables() if t in landed))
    graph = defs.resolve_asset_graph()
    count = 0
    for key in sorted(graph.get_all_asset_keys()):
        if (key.path[0] == "clickhouse") != clickhouse:
            continue
        partitions_def = graph.get(key).partitions_def
        if partitions_def is None:
            partitions = [None]
        else:
            days = landed[key.path[1]] if key.path[0] == "raw" else every_day
            partitions = [d for d in sorted(days) if partitions_def.has_partition_key(d)]
        for partition in partitions:
            instance.report_runless_asset_event(
                AssetMaterialization(asset_key=key, partition=partition)
            )
            count += 1
    return count


def generator_tables() -> list[str]:
    """The tables the generator owns in landing/ (landing.GENERATOR_TABLES)."""
    sys.path.insert(0, str(ROOT / "packages" / "generator"))
    import landing

    return landing.GENERATOR_TABLES


def load_definitions(clickhouse: bool):
    if clickhouse:
        os.environ["CLICKHOUSE_ENABLED"] = "1"
    else:
        os.environ.pop("CLICKHOUSE_ENABLED", None)
    spec = importlib.util.spec_from_file_location(
        "definitions", ROOT / "packages" / "orchestration" / "definitions.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.defs


def summary_line(data: Path) -> str:
    """The Data line; raises FileNotFoundError when no history was generated."""
    config = json.loads((data / "landing" / "saas_config.json").read_text())
    start = date.fromisoformat(config["start"])
    days = sorted(  # the generator's days only, not the app's exposures and conversions
        p for t in generator_tables() for p in (data / "landing" / t).glob("event_date=*")
    )
    as_of = max(date.fromisoformat(p.name.split("=")[1]) for p in days)
    line = f"{config['accounts']} accounts, {(as_of - start).days + 1} days from {start}, latest day {as_of}"
    first, last = last_full_month(as_of)
    if first < start:
        return f"{line}; no full month yet for NR"
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import lake

    nr = (
        lake.connect()
        .sql(
            "SELECT round(sum(amount_eur), 2) FROM core_metrics.revenue_events "
            f"WHERE counts_in_net_revenue AND event_date BETWEEN '{first}' AND '{last}'"
        )
        .fetchone()[0]
    )
    return f"{line}; NR {first:%B %Y}: EUR {nr or 0:,.2f}"


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "wipe":
        print(f"Deleted {len(wipe(data_dir()))} derived paths under {data_dir()}")
    elif command == "drop-clickhouse":
        sys.path.insert(0, str(ROOT / "packages" / "orchestration"))
        import clickhouse_sink

        name = clickhouse_sink.database()
        clickhouse_sink.client().command(f"DROP DATABASE IF EXISTS `{name}`")
        print(f"Dropped ClickHouse database {name}")
    elif command == "record-build":
        from dagster import DagsterInstance

        clickhouse = "--clickhouse" in sys.argv
        with DagsterInstance.get() as instance:
            n = record_build(load_definitions(clickhouse), instance, clickhouse)
        print(f"Recorded {n} materializations in Dagster")
    elif command == "summary":
        try:
            print(summary_line(data_dir()))
        except (FileNotFoundError, ValueError):
            sys.exit(f"No generated data under {data_dir() / 'landing'}")
    else:
        sys.exit(__doc__)

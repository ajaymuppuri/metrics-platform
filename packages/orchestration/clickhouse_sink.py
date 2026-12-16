"""Copy the core_metrics tables from the lake into ClickHouse, one day at a time.

    python packages/orchestration/clickhouse_sink.py load-all [--table T]   every day of every table (make ch-load)
    python packages/orchestration/clickhouse_sink.py tables                  the tables that are copied

Dagster's clickhouse/core_metrics/<table> assets call copy_day() and check_day() for
each partition; `make ch-load` does the same for every day, for a first load or a repair.
See DESIGN.md §7a and ADR-0007.

Why a copy: ClickHouse can't read DuckLake's catalog, and a rebuilt day keeps its old
Parquet file on disk, so reading the files directly would double-count. DuckDB reads a
day through the catalog (read-only, so it's safe while dbt writes), and the day is
swapped into a native MergeTree table:

    TRUNCATE stage; INSERT day into stage; ALTER TABLE t REPLACE PARTITION 'day' FROM stage

A day with no rows in the lake is dropped instead: REPLACE PARTITION refuses an empty
source (ClickHouse error 36), and DROP PARTITION is safe even when the day has no data
(tests/test_clickhouse_replace_partition.py).

Settings (defaults match the local server `make run` starts):
    CLICKHOUSE_HOST localhost, CLICKHOUSE_PORT 8123, CLICKHOUSE_USER default,
    CLICKHOUSE_PASSWORD (empty), CLICKHOUSE_DATABASE core_metrics
"""

import argparse
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import clickhouse_connect
import duckdb
import pyarrow as pa
import yaml

ROOT = Path(__file__).resolve().parents[2]
LAYER = "core_metrics"
DDL_DIR = Path(__file__).resolve().parent / "clickhouse" / LAYER
MANIFEST = ROOT / "dbt" / "target" / "manifest.json"

# DuckDB column types whose values are summed by check_day().
NUMERIC_PREFIXES = (
    "DECIMAL",
    "TINYINT",
    "SMALLINT",
    "INTEGER",
    "BIGINT",
    "HUGEINT",
    "UTINYINT",
    "USMALLINT",
    "UINTEGER",
    "UBIGINT",
    "UHUGEINT",
    "FLOAT",
    "DOUBLE",
)


# -- Settings ------------------------------------------------------------------


def data_dir() -> Path:
    return Path(os.environ.get("METRICS_DATA_DIR", ROOT / "data"))


def database() -> str:
    return os.environ.get("CLICKHOUSE_DATABASE", LAYER)


def client():
    """A clickhouse_connect client for the configured server."""
    return clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
    )


# -- Which tables ----------------------------------------------------------------


def tables_from_manifest(manifest: dict[str, Any]) -> list[str]:
    """The core_metrics tables to copy: every microbatch (daily) model in that layer.

    The time spine is a plain table, so it isn't copied.
    """
    tables = []
    for node in manifest.get("nodes", {}).values():
        config = node.get("config", {})
        if (
            node.get("resource_type") == "model"
            and node.get("schema") == LAYER
            and config.get("incremental_strategy") == "microbatch"
        ):
            tables.append(node.get("alias") or node["name"])
    return sorted(tables)


def copied_tables() -> list[str]:
    if not MANIFEST.exists():
        sys.exit(f"{MANIFEST} doesn't exist. Run `make dbt ARGS=parse` (or `make lake`) first.")
    return tables_from_manifest(json.loads(MANIFEST.read_text()))


def ddl_path(table: str) -> Path:
    return DDL_DIR / f"{table}.sql"


# -- Copy and check -------------------------------------------------------------


def ensure_tables(ch, table: str) -> None:
    """Create the database, the table and its staging copy if they don't exist."""
    path = ddl_path(table)
    if not path.exists():
        raise FileNotFoundError(
            f"No ClickHouse DDL for {LAYER}.{table}: add {path.relative_to(ROOT)} "
            "(copy daily_revenue.sql and match the dbt model's columns)."
        )
    sql = path.read_text().replace("{database}", database())
    lines = [line for line in sql.splitlines() if not line.strip().startswith("--")]
    for statement in "\n".join(lines).split(";"):
        if statement.strip():
            ch.command(statement)


def connect_lake() -> duckdb.DuckDBPyConnection:
    """The lake, attached read-only (as scripts/lake.py does)."""
    catalog = data_dir() / "catalog.sqlite"
    if not catalog.exists():
        raise FileNotFoundError(f"No lake at {data_dir()}. Build it first: make lake")
    con = duckdb.connect()
    con.execute(f"ATTACH 'ducklake:sqlite:{catalog}' AS lake (READ_ONLY)")
    return con


def lake_day(table: str, day: date) -> pa.Table:
    """One day of lake.core_metrics.<table>, read through the catalog, as Arrow."""
    with connect_lake() as con:
        reader = con.execute(
            f"SELECT * FROM lake.{LAYER}.{table} WHERE event_date = ?", [day]
        ).arrow()
        return reader.read_all()  # DuckDB 1.5's .arrow() is a RecordBatchReader


def copy_day(ch, table: str, day: date) -> int:
    """Make one day of the ClickHouse table equal to the lake. Returns the row count."""
    ensure_tables(ch, table)
    db = database()
    target, stage = f"{db}.{table}", f"{db}._stage_{table}"
    rows = lake_day(table, day)

    ch.command(f"TRUNCATE TABLE {stage}")
    if rows.num_rows:
        ch.insert_arrow(f"_stage_{table}", rows, database=db)
        ch.command(f"ALTER TABLE {target} REPLACE PARTITION '{day.isoformat()}' FROM {stage}")
    else:
        ch.command(f"ALTER TABLE {target} DROP PARTITION '{day.isoformat()}'")
    ch.command(f"TRUNCATE TABLE {stage}")
    return rows.num_rows


def check_day(ch, table: str, day: date) -> list[str]:
    """Differences between the lake and ClickHouse for one day; empty means they match.

    Compares the column names and order, the row count, and the sum of every numeric
    column.
    """
    db = database()
    with connect_lake() as con:
        columns = con.execute(
            "SELECT column_name, data_type FROM duckdb_columns() "
            "WHERE database_name = 'lake' AND schema_name = ? AND table_name = ? "
            "ORDER BY column_index",
            [LAYER, table],
        ).fetchall()
        numeric = [name for name, kind in columns if kind.upper().startswith(NUMERIC_PREFIXES)]
        sums = "".join(f', sum("{c}")' for c in numeric)
        lake = con.execute(
            f"SELECT count(*){sums} FROM lake.{LAYER}.{table} WHERE event_date = ?", [day]
        ).fetchone()

    problems = []
    lake_names = [name for name, _ in columns]
    ch_names = [
        row[0]
        for row in ch.query(
            "SELECT name FROM system.columns WHERE database = {db:String} AND table = {t:String} "
            "ORDER BY position",
            parameters={"db": db, "t": table},
        ).result_rows
    ]
    if ch_names != lake_names:
        problems.append(f"columns differ: lake {lake_names}, ClickHouse {ch_names}")
        return problems  # sums by name would be meaningless

    ch_sums = "".join(f", sum(`{c}`)" for c in numeric)
    clickhouse = ch.query(
        f"SELECT count(){ch_sums} FROM {db}.{table} WHERE event_date = {{d:Date}}",
        parameters={"d": day},
    ).result_rows[0]

    if lake[0] != clickhouse[0]:
        problems.append(f"{day}: rows lake {lake[0]}, ClickHouse {clickhouse[0]}")
    elif lake[0]:  # sums are NULL in DuckDB and 0 in ClickHouse for an empty day
        for name, in_lake, in_ch in zip(numeric, lake[1:], clickhouse[1:], strict=True):
            if in_lake != in_ch:
                problems.append(f"{day}: sum({name}) lake {in_lake}, ClickHouse {in_ch}")
    return problems


# -- make ch-load ---------------------------------------------------------------


def lake_days() -> list[date]:
    """lake_start_date (dbt/dbt_project.yml) up to today, like Dagster's partitions."""
    project = yaml.safe_load((ROOT / "dbt" / "dbt_project.yml").read_text())
    day = date.fromisoformat(str(project["vars"]["lake_start_date"]))
    days = []
    while day <= date.today():
        days.append(day)
        day += timedelta(days=1)
    return days


def load_all(tables: list[str]) -> int:
    """Copy and check every day of each table; returns the number of days that mismatch."""
    try:
        ch = client()
    except Exception as e:  # noqa: BLE001 - any failure here means "no server"
        sys.exit(f"Can't reach ClickHouse ({type(e).__name__}: {e}). Is it running? make run")
    mismatched = 0
    for table in tables:
        total = 0
        for day in lake_days():
            rows = copy_day(ch, table, day)
            total += rows
            problems = check_day(ch, table, day)
            mismatched += bool(problems)
            for problem in problems:
                print(f"  ✗ {LAYER}.{table} {problem}")
        print(f"{database()}.{table}: {total:,} rows over {len(lake_days())} days")
    return mismatched


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_load = sub.add_parser("load-all", help="copy every day of every core_metrics table")
    p_load.add_argument("--table", help="only this table, e.g. daily_revenue")
    sub.add_parser("tables", help="list the tables that are copied")
    args = parser.parse_args()

    tables = copied_tables()
    if args.command == "tables":
        print("\n".join(f"{LAYER}.{t}" for t in tables))
        return
    if args.table:
        if args.table not in tables:
            sys.exit(f"{args.table} isn't a copied table. Copied: {', '.join(tables)}")
        tables = [args.table]
    sys.exit(1 if load_all(tables) else 0)


if __name__ == "__main__":
    main()

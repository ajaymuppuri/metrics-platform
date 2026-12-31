"""Load landing files into the lake's raw layer.

    python packages/orchestration/raw_loader.py load-all [table]   load everything landed (make lake)
    python packages/orchestration/raw_loader.py load <table> <day> load one day of a daily table
    python packages/orchestration/raw_loader.py load <table>       reload a whole table

RAW_TABLES lists every raw table as "daily" (landing/<table>/event_date=<day>/batch-NNNN.csv)
or "full" (landing/<table>/full/batch-NNNN.csv; the latest batch is the table, ADR-0008).
Dagster's raw/<table> assets call load_days() / load_full(); the landing sensor decides which
days to load. Loading days replaces them completely with the rows in all files currently in
those days' folders, so a deleted file (make undrop) removes its rows, and a day with no files
left ends up empty. Any number of days is one DELETE and one INSERT, so a fresh 180-day
history is not hundreds of separate replaces.

Raw keeps values exactly as they arrived: every landed column as text (empty stays empty),
plus event_date (daily tables: the folder's day), _batch (the delivery, from the file name)
and _file (the landing file each row came from).
"""

import csv
import os
import re
import sys
from datetime import date
from pathlib import Path

import duckdb
import pyarrow as pa

ROOT = Path(__file__).resolve().parents[2]

# Every raw table and how it lands.
RAW_TABLES: dict[str, str] = {
    "organizations": "full",
    "countries": "full",
    "plans": "full",
    "fx_rates": "daily",
    "accounts": "daily",
    "subscriptions": "daily",
    "invoice_lines": "daily",
    "purchases": "daily",
    "payments": "daily",
    "refunds": "daily",
    "credits": "daily",
    "chargebacks": "daily",
    "product_events": "daily",
    "product_changes": "daily",
    # Landed by the exp-assignments app, not the generator (ADR-0009).
    "exposures": "daily",
    "conversions": "daily",
}
# Columns the loader adds itself; a landed file may carry them too.
ADDED = ("event_date", "_batch", "_file")
BATCH_FILE = re.compile(r"batch-(\d+)\.csv$")


def data_dir() -> Path:
    return Path(os.environ.get("METRICS_DATA_DIR", ROOT / "data"))


def table_dir(table: str) -> Path:
    return data_dir() / "landing" / table


def landing_files(table: str, day: date) -> list[Path]:
    return sorted((table_dir(table) / f"event_date={day.isoformat()}").glob("batch-*.csv"))


def full_files(table: str) -> list[Path]:
    return sorted((table_dir(table) / "full").glob("batch-*.csv"))


def landed_days(table: str) -> list[date]:
    folders = table_dir(table).glob("event_date=*")
    return sorted(
        date.fromisoformat(p.name.split("=")[1]) for p in folders if any(p.glob("batch-*.csv"))
    )


def has_rows(path: Path) -> bool:
    """Whether a landing file has at least one row after its header."""
    with path.open() as f:
        return sum(1 for _ in zip(f, range(2))) > 1


def connect() -> duckdb.DuckDBPyConnection:
    """Attach the lake for writing, with the same settings as dbt's profile."""
    d = data_dir()
    (d / "lake").mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.sql(
        f"ATTACH 'ducklake:sqlite:{d}/catalog.sqlite' AS lake "
        f"(DATA_PATH '{d}/lake/', DATA_INLINING_ROW_LIMIT 0)"
    )
    return con


def loaded_files() -> dict[str, set[str]]:
    """The landing files raw holds, as {"<table>/<day>" or "<table>/full": {file names}}.

    Read-only. A missing catalog or raw table holds nothing."""
    d = data_dir()
    if not (d / "catalog.sqlite").exists():
        return {}
    con = duckdb.connect()
    con.sql(
        f"ATTACH 'ducklake:sqlite:{d}/catalog.sqlite' AS lake (DATA_PATH '{d}/lake/', READ_ONLY)"
    )
    loaded: dict[str, set[str]] = {}
    try:
        for table, kind in RAW_TABLES.items():
            if not table_exists(con, table):
                continue
            day = "event_date" if kind == "daily" else "'full'"
            for folder, name in con.sql(
                f"SELECT DISTINCT {day}, _file FROM lake.raw.{table}"
            ).fetchall():
                loaded.setdefault(f"{table}/{folder}", set()).add(name)
    finally:
        con.close()
    return loaded


def table_exists(con: duckdb.DuckDBPyConnection, table: str) -> bool:
    return bool(
        con.sql(
            "SELECT count(*) FROM duckdb_tables() WHERE database_name = 'lake' "
            f"AND schema_name = 'raw' AND table_name = '{table}'"
        ).fetchone()[0]
    )


def ensure_table(con: duckdb.DuckDBPyConnection, table: str, columns: list[str]) -> None:
    con.sql("CREATE SCHEMA IF NOT EXISTS lake.raw")
    if table_exists(con, table):
        return
    landed = ", ".join(f"{c} VARCHAR" for c in columns)
    daily = RAW_TABLES[table] == "daily"
    con.sql(
        f"CREATE TABLE lake.raw.{table} ({landed}, "
        f"{'event_date DATE, ' if daily else ''}_batch INTEGER, _file VARCHAR)"
    )
    if daily:
        con.sql(f"ALTER TABLE lake.raw.{table} SET PARTITIONED BY (event_date)")


def read_files(paths: list[Path], day: date | None) -> tuple[list[str], list[dict]]:
    """The landed columns and every row of the files, with the loader's own columns added."""
    columns: list[str] = []
    rows = []
    for path in paths:
        with path.open(newline="") as f:
            reader = csv.DictReader(f)
            landed = [c for c in reader.fieldnames if c not in ADDED]
            columns = columns or landed
            if landed != columns:
                raise ValueError(f"{path.name}: columns {landed} differ from {columns}")
            batch = int(BATCH_FILE.search(path.name).group(1))
            for line, row in enumerate(reader, start=2):
                if "event_date" in row and row["event_date"].strip() != str(day):
                    raise ValueError(
                        f"{path.name} line {line}: event_date {row['event_date']!r} doesn't match "
                        f"its folder ({day}). Every row must sit in its own day's folder."
                    )
                rows.append(
                    {c: row[c] for c in columns}
                    | {"_batch": batch, "_file": path.name}
                    | ({"event_date": day} if day else {})
                )
    return columns, rows


def replace(table: str, columns: list[str], rows: list[dict], days: list[date] | None) -> None:
    """Replace `days` (or the whole table, if None) with `rows`, in one transaction."""
    with connect() as con:
        if columns:
            ensure_table(con, table, columns)
        elif not table_exists(con, table):
            return  # nothing landed and nothing loaded before
        con.sql("BEGIN TRANSACTION")
        if days is None:
            con.sql(f"DELETE FROM lake.raw.{table}")
        else:
            con.register("days", pa.table({"d": pa.array(days, pa.date32())}))
            con.sql(f"DELETE FROM lake.raw.{table} WHERE event_date IN (SELECT d FROM days)")
        if rows:
            # One INSERT, so each day is written as one Parquet file (not one per row).
            batch = pa.table({c: [r[c] for r in rows] for c in rows[0]})
            con.register("new_rows", batch)
            con.sql(f"INSERT INTO lake.raw.{table} BY NAME SELECT * FROM new_rows")
        con.sql("COMMIT")


def load_days(table: str, days: list[date]) -> dict[str, int | list[str]]:
    """Replace days of a daily raw table with the rows in those days' landing files."""
    if RAW_TABLES[table] != "daily":
        raise ValueError(f"raw.{table} is a full table: use load_full()")
    columns, rows, files = [], [], []
    for day in sorted(set(days)):
        paths = landing_files(table, day)
        day_columns, day_rows = read_files(paths, day)
        if columns and day_columns and day_columns != columns:
            raise ValueError(f"raw.{table} {day}: columns {day_columns} differ from {columns}")
        columns = columns or day_columns
        rows += day_rows
        files += [p.name for p in paths]
    replace(table, columns, rows, sorted(set(days)))
    return {"rows": len(rows), "files": files}


def load_day(table: str, day: date) -> dict[str, int | list[str]]:
    return load_days(table, [day])


def load_full(table: str) -> dict[str, int | list[str]]:
    """Replace a whole table with the rows of its latest batch in landing/<table>/full/."""
    if RAW_TABLES[table] != "full":
        raise ValueError(f"raw.{table} is a daily table: use load_days()")
    latest = full_files(table)[-1:]
    columns, rows = read_files(latest, None)
    replace(table, columns, rows, None)
    return {"rows": len(rows), "files": [p.name for p in latest]}


def load_all(table: str | None = None) -> dict[str, dict]:
    """Load every landed day of every table (or of one table): one replace per table."""
    results = {}
    for name in [table] if table else RAW_TABLES:
        if RAW_TABLES[name] == "full":
            if full_files(name):
                results[name] = load_full(name)
        elif landed_days(name):
            results[name] = load_days(name, landed_days(name))
    return results


def describe(table: str, label: str, result: dict) -> str:
    return f"raw.{table} {label}: {result['rows']} rows from {len(result['files'])} file(s)"


def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["load-all"] and len(args) <= 2:
        table = args[1] if len(args) == 2 else None
        if table and table not in RAW_TABLES:
            sys.exit(f"Unknown table {table!r}. Tables: {', '.join(RAW_TABLES)}")
        results = load_all(table)
        if not results:
            sys.exit("No landing files. Write the starting history first: make lake")
        for name, result in results.items():
            print(describe(name, "all" if RAW_TABLES[name] == "daily" else "full", result))
    elif args[:1] == ["load"] and len(args) in (2, 3) and args[1] in RAW_TABLES:
        if RAW_TABLES[args[1]] == "full":
            print(describe(args[1], "full", load_full(args[1])))
        elif len(args) == 3:
            day = date.fromisoformat(args[2])
            print(describe(args[1], str(day), load_day(args[1], day)))
        else:
            sys.exit(__doc__)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()

"""Load landing files into the lake's raw layer, one day at a time.

    python packages/orchestration/raw_loader.py load-all     load every landed day (used by make lake)
    python packages/orchestration/raw_loader.py load <day>   load one day

Dagster's raw/spike_events asset calls load_day() for one partition; the landing
sensor decides which days to load. Loading a day replaces it completely with the
rows in all files currently in that day's folder, so a deleted file (make undrop)
removes its rows, and a day with no files left ends up empty.

Raw keeps values exactly as they arrived (all text except event_date and _batch),
plus _file: the landing file each row came from.
"""

import csv
import os
import sys
from datetime import date
from pathlib import Path

import duckdb
import pyarrow as pa

ROOT = Path(__file__).resolve().parents[2]
TABLE = "spike_events"


def data_dir() -> Path:
    return Path(os.environ.get("METRICS_DATA_DIR", ROOT / "data"))


def landing_files(day: date, table: str = TABLE) -> list[Path]:
    return sorted(
        (data_dir() / "landing" / table / f"event_date={day.isoformat()}").glob("batch-*.csv")
    )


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


def ensure_table(con: duckdb.DuckDBPyConnection) -> None:
    con.sql("CREATE SCHEMA IF NOT EXISTS lake.raw")
    exists = con.sql(
        "SELECT count(*) FROM duckdb_tables() WHERE database_name = 'lake' "
        f"AND schema_name = 'raw' AND table_name = '{TABLE}'"
    ).fetchone()[0]
    if not exists:
        con.sql(
            f"""CREATE TABLE lake.raw.{TABLE} (
                event_id   VARCHAR,
                event_date DATE,
                plan_tier  VARCHAR,
                amount_eur VARCHAR,
                _batch     INTEGER,
                _file      VARCHAR
            )"""
        )
        con.sql(f"ALTER TABLE lake.raw.{TABLE} SET PARTITIONED BY (event_date)")


def read_day(day: date) -> list[tuple]:
    rows = []
    for path in landing_files(day):
        with path.open(newline="") as f:
            for line, row in enumerate(csv.DictReader(f), start=2):
                if row["event_date"].strip() != day.isoformat():
                    raise ValueError(
                        f"{path.name} line {line}: event_date {row['event_date']!r} doesn't match "
                        f"its folder ({day}). Every row must sit in its own day's folder."
                    )
                rows.append(
                    (
                        row["event_id"],
                        day,
                        row["plan_tier"],
                        row["amount_eur"],
                        int(row["_batch"]),
                        path.name,
                    )
                )
    return rows


def load_day(day: date) -> dict[str, int | list[str]]:
    """Replace one day of raw.spike_events with the rows in that day's landing files."""
    rows = read_day(day)
    with connect() as con:
        ensure_table(con)
        con.sql("BEGIN TRANSACTION")
        con.execute(f"DELETE FROM lake.raw.{TABLE} WHERE event_date = ?", [day])
        if rows:
            # One INSERT per day, so the day is written as one Parquet file (not one per row).
            batch = pa.table(
                list(zip(*rows, strict=True)),
                names=["event_id", "event_date", "plan_tier", "amount_eur", "_batch", "_file"],
            )
            con.register("day_rows", batch)
            con.sql(f"INSERT INTO lake.raw.{TABLE} SELECT * FROM day_rows")
        con.sql("COMMIT")
    return {"rows": len(rows), "files": [p.name for p in landing_files(day)]}


def landed_days() -> list[date]:
    folders = (data_dir() / "landing" / TABLE).glob("event_date=*")
    return sorted(
        date.fromisoformat(p.name.split("=")[1]) for p in folders if any(p.glob("batch-*.csv"))
    )


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "load-all":
        days = landed_days()
        if not days:
            sys.exit("No landing files. Write the starting history first: make lake")
        for day in days:
            result = load_day(day)
            print(f"raw.{TABLE} {day}: {result['rows']} rows from {len(result['files'])} file(s)")
    elif len(sys.argv) == 3 and sys.argv[1] == "load":
        day = date.fromisoformat(sys.argv[2])
        result = load_day(day)
        print(f"raw.{TABLE} {day}: {result['rows']} rows from {len(result['files'])} file(s)")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()

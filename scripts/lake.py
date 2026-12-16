"""Query the local lake with plain SQL, read-only.

    python scripts/lake.py tables                     every table, grouped by layer, with row counts
    python scripts/lake.py show base.invoice_lines     preview a table (--limit N, default 20)
    python scripts/lake.py sql "select ... "          run any SQL; tables are layer.table

Run through make: `make tables`, `make show T=...`, `make sql Q="..."`.

The lake is attached read-only, so nothing here can change it, and it's safe
to run while dbt or Dagster is writing. The data folder is read from the
catalog itself, so only METRICS_DATA_DIR (default: data/) is needed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
LAYERS = ["raw", "base", "core_metrics", "presentation"]


def connect() -> duckdb.DuckDBPyConnection:
    data_dir = Path(os.environ.get("METRICS_DATA_DIR", ROOT / "data"))
    catalog = data_dir / "catalog.sqlite"
    if not catalog.exists():
        sys.exit(f"No lake at {data_dir}. Build it first: make dbt")
    con = duckdb.connect()
    con.sql(f"ATTACH 'ducklake:sqlite:{catalog}' AS lake (READ_ONLY)")
    con.sql("USE lake")
    return con


def tables(con: duckdb.DuckDBPyConnection) -> None:
    found = con.sql(
        "SELECT schema_name, table_name FROM duckdb_tables() "
        "WHERE database_name = 'lake' ORDER BY schema_name, table_name"
    ).fetchall()
    by_layer: dict[str, list[str]] = {}
    for schema, table in found:
        by_layer.setdefault(schema, []).append(table)

    for layer in LAYERS + sorted(set(by_layer) - set(LAYERS)):
        names = by_layer.get(layer, [])
        label = layer if layer in LAYERS else f"{layer} (not a layer; from an older build?)"
        print(f"\n{label}")
        if not names:
            print("  (no tables yet)")
        for name in names:
            rows = con.sql(f'SELECT count(*) FROM "{layer}"."{name}"').fetchone()[0]
            print(f"  {f'{layer}.{name}':<40} {rows:>8,} rows")
    print('\nPreview one: make show T=<layer>.<table>    Query: make sql Q="select ..."')


def show(con: duckdb.DuckDBPyConnection, table: str, limit: int) -> None:
    if "." not in table:
        sys.exit(
            f"Use layer.table, e.g. base.invoice_lines (got {table!r}). List them: make tables"
        )
    layer, name = table.split(".", 1)
    con.sql(f'SELECT * FROM "{layer}"."{name}" LIMIT {int(limit)}').show(max_rows=limit)


def sql(con: duckdb.DuckDBPyConnection, query: str, limit: int) -> None:
    result = con.sql(query)
    if result is not None:
        result.show(max_rows=limit)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("tables", help="list every table by layer")
    p_show = sub.add_parser("show", help="preview a table")
    p_show.add_argument("table", help="layer.table, e.g. base.invoice_lines")
    p_show.add_argument("--limit", type=int, default=20)
    p_sql = sub.add_parser("sql", help="run SQL")
    p_sql.add_argument("query")
    p_sql.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()

    try:
        with connect() as con:
            if args.command == "tables":
                tables(con)
            elif args.command == "show":
                show(con, args.table, args.limit)
            else:
                sql(con, args.query, args.limit)
    except duckdb.Error as e:
        sys.exit(f"Query failed: {str(e).splitlines()[0]}")


if __name__ == "__main__":
    main()

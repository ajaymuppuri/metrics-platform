"""dbt, DuckLake (SQLite catalog) and MetricFlow working together, on the revenue fixture.

The revenue fixture (tests/fixtures/revenue/), built into a lake, proves four claims:

1. `dbt build` writes DuckLake tables partitioned by event_date.
2. Rebuilding one day leaves the other days untouched (test_dbt_rebuilds.py).
3. dbt and MetricFlow return the expected numbers.
4. Another process can read the lake while dbt writes to it (test_dbt_rebuilds.py).

Claims 1 and 3 only read, so they use the shared `starting_history` lake (conftest.py): the
fixture landed, loaded into raw and built through all four layers with HISTORY_WINDOW
(raw -> base -> core_metrics.revenue_events and daily_revenue -> presentation.daily_revenue).
Claims 2 and 4 write, so they build their own lake. A small generated lake is in
test_small_lake.py. The helpers the test files share (landing the fixture, running dbt and
mf, the hand-worked values) are in lakes.py.
"""

from __future__ import annotations

import csv
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

from lakes import (
    DATES,
    EXPECTED_DAILY_NR,
    NR_FROM_ROLLUP,
    ROOT,
    connect,
    lake_net_revenue,
    run,
)


def test_build_writes_tables_partitioned_by_event_date(starting_history: Path):
    for table in ["daily_revenue", "revenue_events"]:
        table_dir = starting_history / "lake" / "core_metrics" / table
        partitions = sorted(p.name for p in table_dir.iterdir() if p.is_dir())
        assert partitions == [f"event_date={d}" for d in DATES], table
        for partition in partitions:
            assert list((table_dir / partition).glob("*.parquet")), f"no Parquet in {partition}"


def test_each_layer_builds_its_table(starting_history: Path):
    with connect(starting_history) as con:
        tables = {
            f"{schema}.{table}"
            for schema, table in con.sql(
                "SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = 'lake'"
            ).fetchall()
        }
    revenue_tables = {
        "organizations", "countries", "plans", "fx_rates", "accounts", "subscriptions",
        "invoice_lines", "purchases", "payments", "refunds", "credits", "chargebacks",
    }  # fmt: skip
    assert tables == {
        "raw.exposures",  # header-only on every fixture day: empty, but there
        "raw.conversions",
        "core_metrics.revenue_events",
        "core_metrics.daily_revenue",
        "core_metrics.metricflow_time_spine",
        "core_metrics.experiment_visitors",  # from the empty base tables: empty too
        "presentation.daily_revenue",
        *(f"raw.{t}" for t in revenue_tables),
        *(f"base.{t}" for t in revenue_tables),
        "base.exposures",  # built from the empty raw tables: empty too
        "base.conversions",
    }


def test_the_app_tables_exist_empty_on_the_revenue_fixture(starting_history: Path):
    """The fixture has no experiment events: `landing.py fixture` writes a header-only exposures
    and conversions file on each of its 3 days, so both raw tables exist with 0 rows, and the
    `starting_history` fixture's `dbt build` above passed with them."""
    with connect(starting_history) as con:
        counts = {
            t: con.sql(f"SELECT count(*) FROM lake.raw.{t}").fetchone()[0]
            for t in ["exposures", "conversions"]
        }
    assert counts == {"exposures": 0, "conversions": 0}


def test_dbt_model_has_expected_values(starting_history: Path):
    assert lake_net_revenue(starting_history) == EXPECTED_DAILY_NR


def test_metricflow_returns_expected_daily_totals(starting_history: Path, tmp_path: Path):
    out = tmp_path / "mf.csv"
    run(
        "mf",
        "query",
        "--metrics",
        "net_revenue",
        "--group-by",
        "metric_time__day",
        "--csv",
        str(out),
        data_dir=starting_history,
    )
    with out.open() as f:
        from_mf = {
            row["metric_time__day"][:10]: Decimal(row["net_revenue"]) for row in csv.DictReader(f)
        }
    assert from_mf == EXPECTED_DAILY_NR


def test_metricflow_validates_semantic_layer_against_the_lake(starting_history: Path):
    result = run("mf", "validate-configs", data_dir=starting_history)
    assert "ERRORS: 0" in result.stdout + result.stderr


def test_lake_commands_query_every_layer_read_only(starting_history: Path):
    """`make tables` / `make sql` (scripts/lake.py) see every layer and can't write."""
    script = [sys.executable, str(ROOT / "scripts" / "lake.py")]
    env = {**os.environ, "METRICS_DATA_DIR": str(starting_history)}

    listing = subprocess.run(
        [*script, "tables"], env=env, capture_output=True, text=True, check=True
    )
    for table in [
        "raw.invoice_lines",
        "base.invoice_lines",
        "core_metrics.revenue_events",
        "core_metrics.daily_revenue",
        "presentation.daily_revenue",
    ]:
        assert table in listing.stdout

    query = subprocess.run(
        [*script, "sql", f"select sum({NR_FROM_ROLLUP}) as total from core_metrics.daily_revenue"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "4633.89" in query.stdout  # 4,641.09 - 6.00 - 1.20

    write = subprocess.run(
        [*script, "sql", "delete from raw.invoice_lines"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert write.returncode != 0
    assert "read-only" in write.stderr

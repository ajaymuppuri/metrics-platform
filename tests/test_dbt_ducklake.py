"""Spike: prove dbt, DuckLake (SQLite catalog) and MetricFlow work together.

Builds the spike project into a temporary lake and checks the four claims from
docs/ROADMAP.md, PR 1:

1. `dbt build` writes a DuckLake table partitioned by event_date.
2. Rebuilding one day leaves the other days untouched.
3. dbt and MetricFlow return the expected numbers.
4. Another process can read the lake while dbt writes to it.

The spike flows through all four layers: raw.spike_events -> base.spike_events ->
core_metrics.spike_daily_revenue -> presentation.spike_daily_revenue.
"""

from __future__ import annotations

import csv
import os
import subprocess
import sys
import textwrap
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parent.parent
DBT_PROJECT = ROOT / "dbt"
BIN = Path(sys.executable).parent
DATES = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]

# Expected results, worked out by hand from examples/landing/spike_events.csv.
# They are fixed on purpose: if the seed changes, these must be updated too.
EXPECTED_BY_DAY_AND_TIER = {
    ("2026-11-01", "starter"): Decimal("10.00"),
    ("2026-11-01", "pro"): Decimal("98.00"),  # 49 + 49
    ("2026-11-02", "starter"): Decimal("10.00"),
    ("2026-11-02", "pro"): Decimal("-49.00"),
    ("2026-11-02", "enterprise"): Decimal("499.00"),
    ("2026-11-03", "starter"): Decimal("20.00"),  # 10 + 10
    ("2026-11-03", "pro"): Decimal("49.00"),
    ("2026-11-03", "enterprise"): Decimal("499.00"),
    ("2026-11-04", "starter"): Decimal("-10.00"),
    ("2026-11-04", "pro"): Decimal("49.00"),
    ("2026-11-05", "starter"): Decimal("10.00"),
    ("2026-11-05", "pro"): Decimal("49.00"),
    ("2026-11-05", "enterprise"): Decimal("499.00"),
}
EXPECTED_DAILY_TOTALS = {
    "2026-11-01": Decimal("108.00"),  # 10 + 49 + 49
    "2026-11-02": Decimal("460.00"),  # 10 + 499 - 49
    "2026-11-03": Decimal("568.00"),  # 10 + 10 + 49 + 499
    "2026-11-04": Decimal("39.00"),  # 49 - 10
    "2026-11-05": Decimal("558.00"),  # 499 + 49 + 10
}


def write_landing_and_load_raw(data_dir: Path) -> None:
    """`make lake` without dbt: starting history into landing, then every day into raw.

    Also lands the revenue fixture (tests/fixtures/revenue/), so every raw table that `base`
    reads exists. The fixture needs an empty landing folder, so it goes first.
    """
    env = {**os.environ, "METRICS_DATA_DIR": str(data_dir)}
    for script, args in [
        ("packages/generator/landing.py", ["fixture"]),
        ("packages/generator/landing.py", ["init"]),
        ("packages/orchestration/raw_loader.py", ["load-all"]),
    ]:
        subprocess.run(
            [sys.executable, str(ROOT / script), *args], env=env, check=True, capture_output=True
        )


# The starting history, the revenue fixture and the spike data all sit in these days: building
# only them (not the 180 days from lake_start_date) halves the build time.
HISTORY_WINDOW = ("--event-time-start", "2026-11-01", "--event-time-end", "2026-11-06")


def dbt_target(data_dir: Path) -> Path:
    """Where `run` makes dbt write its artifacts for this lake (manifest, semantic manifest)."""
    return data_dir / "dbt_target"


def run(tool: str, *args: str, data_dir: Path, check: bool = True) -> subprocess.CompletedProcess:
    """Run dbt or mf from the dbt project folder against the given lake.

    dbt's artifacts and log go to folders inside `data_dir`, not to dbt/target and dbt/logs:
    tests run in parallel (pytest-xdist), and builds in several processes must not rewrite
    the same manifest. (`mf` still reads dbt/target/semantic_manifest.json, which conftest.py
    keeps current with one `dbt parse` before the workers start.)
    """
    env = {
        **os.environ,
        "METRICS_DATA_DIR": str(data_dir),
        "DBT_PROFILES_DIR": str(DBT_PROJECT),
        "DBT_TARGET_PATH": str(dbt_target(data_dir)),
        "DBT_LOG_PATH": str(data_dir / "dbt_logs"),
        "DO_NOT_TRACK": "1",
    }
    result = subprocess.run(
        [str(BIN / tool), *args],
        cwd=DBT_PROJECT,
        env=env,
        capture_output=True,
        text=True,
        check=False,  # failures are reported below with dbt's output
    )
    if check and result.returncode != 0:
        pytest.fail(
            f"{tool} {' '.join(args)} failed:\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}"
        )
    return result


def connect(data_dir: Path, read_only: bool = True) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    mode = ", READ_ONLY" if read_only else ""
    con.sql(
        f"ATTACH 'ducklake:sqlite:{data_dir}/catalog.sqlite' AS lake "
        f"(DATA_PATH '{data_dir}/lake/', DATA_INLINING_ROW_LIMIT 0{mode})"
    )
    return con


def lake_revenue(data_dir: Path) -> dict[tuple[str, str], Decimal]:
    with connect(data_dir) as con:
        rows = con.sql(
            "SELECT event_date::varchar, plan_tier, revenue_eur FROM lake.core_metrics.spike_daily_revenue"
        ).fetchall()
    return {(d, t): v for d, t, v in rows}


@pytest.fixture(scope="module")
def lake(tmp_path_factory) -> Path:
    """The starting history (examples/landing) landed, loaded into raw, and built."""
    data_dir = tmp_path_factory.mktemp("data")
    write_landing_and_load_raw(data_dir)
    run("dbt", "build", "--full-refresh", *HISTORY_WINDOW, data_dir=data_dir)
    return data_dir


def test_build_writes_table_partitioned_by_event_date(lake: Path):
    table_dir = lake / "lake" / "core_metrics" / "spike_daily_revenue"
    partitions = sorted(p.name for p in table_dir.iterdir() if p.is_dir())
    assert partitions == [f"event_date={d}" for d in DATES]
    for partition in partitions:
        assert list((table_dir / partition).glob("*.parquet")), f"no Parquet files in {partition}"


def test_each_layer_builds_its_table(lake: Path):
    with connect(lake) as con:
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
        "raw.spike_events",
        "base.spike_events",
        "core_metrics.spike_daily_revenue",
        "core_metrics.revenue_events",
        "core_metrics.daily_revenue",
        "core_metrics.metricflow_time_spine",
        "presentation.spike_daily_revenue",
        "presentation.daily_revenue",
        *(f"raw.{t}" for t in revenue_tables),
        *(f"base.{t}" for t in revenue_tables),
    }


def test_base_cleans_raw(lake: Path):
    with connect(lake) as con:
        raw_count, raw_tiers = con.sql(
            "SELECT count(*), list(DISTINCT plan_tier ORDER BY plan_tier) FROM lake.raw.spike_events"
        ).fetchone()
        base_count, base_tiers, distinct_ids = con.sql(
            "SELECT count(*), list(DISTINCT plan_tier ORDER BY plan_tier), count(DISTINCT event_id) "
            "FROM lake.base.spike_events"
        ).fetchone()
        amount_type = con.sql(
            "SELECT data_type FROM duckdb_columns() WHERE database_name = 'lake' "
            "AND schema_name = 'base' AND table_name = 'spike_events' AND column_name = 'amount_eur'"
        ).fetchone()[0]

    # raw keeps what arrived: event 3 twice, plan names as written.
    assert raw_count == 16
    assert raw_tiers == [
        " Starter",
        "ENTERPRISE",
        "Enterprise",
        "Pro",
        "enterprise",
        "pro",
        "pro ",
        "starter",
    ]
    # base: the duplicate is gone, names are normalised, amounts are numbers.
    assert base_count == distinct_ids == 15
    assert base_tiers == ["enterprise", "pro", "starter"]
    assert amount_type == "DECIMAL(18,2)"


def test_dbt_model_has_expected_values(lake: Path):
    assert lake_revenue(lake) == EXPECTED_BY_DAY_AND_TIER


def test_presentation_has_one_row_per_day_with_a_column_per_tier(lake: Path):
    with connect(lake) as con:
        rows = con.sql(
            "SELECT event_date::varchar, starter_eur, pro_eur, enterprise_eur, total_eur "
            "FROM lake.presentation.spike_daily_revenue ORDER BY 1"
        ).fetchall()
    zero = Decimal("0.00")
    expected = [
        (
            day,
            EXPECTED_BY_DAY_AND_TIER.get((day, "starter"), zero),
            EXPECTED_BY_DAY_AND_TIER.get((day, "pro"), zero),
            EXPECTED_BY_DAY_AND_TIER.get((day, "enterprise"), zero),
            EXPECTED_DAILY_TOTALS[day],
        )
        for day in DATES
    ]
    assert rows == expected


def test_metricflow_returns_expected_daily_totals(lake: Path, tmp_path: Path):
    out = tmp_path / "mf.csv"
    run(
        "mf",
        "query",
        "--metrics",
        "spike_revenue",
        "--group-by",
        "metric_time__day",
        "--csv",
        str(out),
        data_dir=lake,
    )
    with out.open() as f:
        from_mf = {
            row["metric_time__day"][:10]: Decimal(row["spike_revenue"]) for row in csv.DictReader(f)
        }
    assert from_mf == EXPECTED_DAILY_TOTALS


def test_rebuilding_one_day_leaves_other_days_untouched(lake: Path):
    # Corrupt two days directly in the lake.
    with connect(lake, read_only=False) as con:
        con.sql(
            "UPDATE lake.core_metrics.spike_daily_revenue SET revenue_eur = -1 "
            "WHERE event_date IN ('2026-11-02', '2026-11-03')"
        )

    # Rebuild only 2026-11-03.
    run(
        "dbt",
        "run",
        "--select",
        "core_metrics_spike_daily_revenue",
        "--event-time-start",
        "2026-11-03",
        "--event-time-end",
        "2026-11-04",
        data_dir=lake,
    )
    after = lake_revenue(lake)

    for (day, tier), value in EXPECTED_BY_DAY_AND_TIER.items():
        if day == "2026-11-03":
            assert after[(day, tier)] == value, "the rebuilt day should be restored"
        elif day == "2026-11-02":
            assert after[(day, tier)] == Decimal("-1.00"), (
                "the other corrupted day must not be touched"
            )
        else:
            assert after[(day, tier)] == value, "untouched days must keep their values"

    # Put the lake back for any later tests.
    run("dbt", "build", "--full-refresh", *HISTORY_WINDOW, data_dir=lake)
    assert lake_revenue(lake) == EXPECTED_BY_DAY_AND_TIER


def test_another_process_can_read_while_dbt_writes(lake: Path, tmp_path: Path):
    reader = tmp_path / "reader.py"
    reader.write_text(
        textwrap.dedent(
            f"""
            import duckdb, time
            ok = failed = 0
            errors = set()
            deadline = time.time() + 120
            while time.time() < deadline:
                try:
                    con = duckdb.connect()
                    con.sql("ATTACH 'ducklake:sqlite:{lake}/catalog.sqlite' AS lake "
                            "(DATA_PATH '{lake}/lake/', READ_ONLY)")
                    con.sql("SELECT sum(revenue_eur) FROM lake.core_metrics.spike_daily_revenue").fetchall()
                    con.close()
                    ok += 1
                except Exception as e:
                    failed += 1
                    errors.add(str(e).splitlines()[0])
                try:
                    open("{tmp_path}/stop").close()
                    break
                except FileNotFoundError:
                    pass
            print(ok, failed, sorted(errors))
            """
        )
    )
    proc = subprocess.Popen([sys.executable, str(reader)], stdout=subprocess.PIPE, text=True)
    try:
        run("dbt", "build", "--full-refresh", *HISTORY_WINDOW, data_dir=lake)
    finally:
        (tmp_path / "stop").touch()
        out, _ = proc.communicate(timeout=60)
    ok, failed, errors = out.split(" ", 2)
    assert int(ok) > 0, "the reader never got a result"
    assert int(failed) == 0, f"reads failed while dbt was writing: {errors}"


def test_metricflow_validates_semantic_layer_against_the_lake(lake: Path):
    result = run("mf", "validate-configs", data_dir=lake)
    assert "ERRORS: 0" in result.stdout + result.stderr


def test_lake_commands_query_every_layer_read_only(lake: Path):
    """`make tables` / `make sql` (scripts/lake.py) see every layer and can't write."""
    script = [sys.executable, str(ROOT / "scripts" / "lake.py")]
    env = {**os.environ, "METRICS_DATA_DIR": str(lake)}

    listing = subprocess.run(
        [*script, "tables"], env=env, capture_output=True, text=True, check=True
    )
    for table in [
        "raw.spike_events",
        "base.spike_events",
        "core_metrics.spike_daily_revenue",
        "presentation.spike_daily_revenue",
    ]:
        assert table in listing.stdout

    query = subprocess.run(
        [*script, "sql", "select sum(total_eur) as total from presentation.spike_daily_revenue"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "1733.00" in query.stdout  # 108 + 460 + 568 + 39 + 558

    write = subprocess.run(
        [*script, "sql", "delete from raw.spike_events"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert write.returncode != 0
    assert "read-only" in write.stderr

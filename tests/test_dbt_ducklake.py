"""dbt, DuckLake (SQLite catalog) and MetricFlow working together, on the revenue fixture.

Builds the revenue fixture (tests/fixtures/revenue/) into a temporary lake and checks four claims:

1. `dbt build` writes DuckLake tables partitioned by event_date.
2. Rebuilding one day leaves the other days untouched.
3. dbt and MetricFlow return the expected numbers.
4. Another process can read the lake while dbt writes to it.

Also here: the helpers the other test files share (landing the fixture, running dbt and mf).
The fixture flows through all four layers: raw -> base -> core_metrics.revenue_events and
daily_revenue -> presentation.daily_revenue.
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
DATES = ["2026-11-01", "2026-11-02", "2026-11-03"]  # the days the fixture has money on

# Net revenue per day, worked out by hand from the fixture (tests/fixtures/revenue/README.md),
# in EUR at each event's own day's rate. They are fixed on purpose: if the fixture changes,
# these must be updated too.
EXPECTED_DAILY_NR = {
    # 11-01: invoice lines 49.00 + 49.00 + 59.00 x 0.90 + 59.00 x 0.90 + 799 x 0.011 + 4,990.00
    #   = 49 + 49 + 53.10 + 53.10 + 8.79 + 4,990 = 5,202.99; discounts 9.80 + 499.00 = 508.80;
    #   a3's lost chargeback 59.00 x 0.90 = 53.10 (filed under its payment date, 11-01)
    #   5,202.99 - 508.80 - 53.10 = 4,641.09
    "2026-11-01": Decimal("4641.09"),
    # 11-02: purchases 20.00 + 25.00 x 0.92 = 43.00, minus a2's refund 49.00
    "2026-11-02": Decimal("-6.00"),
    # 11-03: a5's credit 100 INR x 0.012 = 1.20
    "2026-11-03": Decimal("-1.20"),
}
# The sum of the three days is 4,641.09 - 6.00 - 1.20 = 4,633.89, the total in test_core_metrics.py.
NR_FROM_ROLLUP = (
    "gross_billed_eur + purchases_eur - discounts_eur - credits_eur - refunds_eur"
    " - lost_chargebacks_eur"
)


def write_landing_and_load_raw(data_dir: Path) -> None:
    """`make lake` without dbt: the revenue fixture (tests/fixtures/revenue/) into landing, then
    every day into raw."""
    env = {**os.environ, "METRICS_DATA_DIR": str(data_dir)}
    for script, args in [
        ("packages/generator/landing.py", ["fixture"]),
        ("packages/orchestration/raw_loader.py", ["load-all"]),
    ]:
        subprocess.run(
            [sys.executable, str(ROOT / script), *args], env=env, check=True, capture_output=True
        )


# The revenue fixture sits in these days: building only them (not the 180 days from
# lake_start_date) keeps the build short.
HISTORY_WINDOW = ("--event-time-start", "2026-11-01", "--event-time-end", "2026-11-06")

# The experiment fixture (tests/fixtures/experiments/, see its README) covers 11-01..11-09.
EXPERIMENT_FIXTURE = ROOT / "tests" / "fixtures" / "experiments"
EXPERIMENT_WINDOW = ("--event-time-start", "2026-11-01", "--event-time-end", "2026-11-10")


def write_experiment_landing_and_load_raw(data_dir: Path) -> None:
    """The experiment fixture's exposures and conversions into landing, as the app would write
    them, then the revenue fixture on top (`landing.py fixture`), then every day into raw.

    The app's files go first: `fixture` writes its header-only exposures and conversions batch
    only into days that have no file of that table yet, so on 11-01..11-03 it writes none and
    each day's rows come from the experiment fixture alone. Revenue tables have files on
    11-01..11-03 only; their later days load as nothing and build empty."""
    for path in sorted(EXPERIMENT_FIXTURE.glob("*/event_date=*/batch-*.csv")):
        target = data_dir / "landing" / path.relative_to(EXPERIMENT_FIXTURE)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")  # atomic, like every landing write
        tmp.write_bytes(path.read_bytes())
        os.replace(tmp, target)
    write_landing_and_load_raw(data_dir)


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


def lake_net_revenue(data_dir: Path) -> dict[str, Decimal]:
    with connect(data_dir) as con:
        rows = con.sql(
            f"SELECT event_date::varchar, sum({NR_FROM_ROLLUP}) "
            "FROM lake.core_metrics.daily_revenue GROUP BY 1"
        ).fetchall()
    return dict(rows)


@pytest.fixture(scope="module")
def lake(tmp_path_factory) -> Path:
    """The revenue fixture landed, loaded into raw, and built."""
    data_dir = tmp_path_factory.mktemp("data")
    write_landing_and_load_raw(data_dir)
    run("dbt", "build", "--full-refresh", *HISTORY_WINDOW, data_dir=data_dir)
    return data_dir


def test_build_writes_tables_partitioned_by_event_date(lake: Path):
    for table in ["daily_revenue", "revenue_events"]:
        table_dir = lake / "lake" / "core_metrics" / table
        partitions = sorted(p.name for p in table_dir.iterdir() if p.is_dir())
        assert partitions == [f"event_date={d}" for d in DATES], table
        for partition in partitions:
            assert list((table_dir / partition).glob("*.parquet")), f"no Parquet in {partition}"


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


def test_the_app_tables_exist_empty_on_the_revenue_fixture(lake: Path):
    """The fixture has no experiment events: `landing.py fixture` writes a header-only exposures
    and conversions file on each of its 3 days, so both raw tables exist with 0 rows, and the
    `lake` fixture's `dbt build` above passed with them."""
    with connect(lake) as con:
        counts = {
            t: con.sql(f"SELECT count(*) FROM lake.raw.{t}").fetchone()[0]
            for t in ["exposures", "conversions"]
        }
    assert counts == {"exposures": 0, "conversions": 0}


def test_dbt_model_has_expected_values(lake: Path):
    assert lake_net_revenue(lake) == EXPECTED_DAILY_NR


def test_metricflow_returns_expected_daily_totals(lake: Path, tmp_path: Path):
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
        data_dir=lake,
    )
    with out.open() as f:
        from_mf = {
            row["metric_time__day"][:10]: Decimal(row["net_revenue"]) for row in csv.DictReader(f)
        }
    assert from_mf == EXPECTED_DAILY_NR


def test_rebuilding_one_day_leaves_other_days_untouched(lake: Path):
    # Corrupt two days directly in the lake: a gross billed amount that is nowhere in the fixture.
    with connect(lake, read_only=False) as con:
        con.sql(
            "UPDATE lake.core_metrics.daily_revenue SET gross_billed_eur = 1000 "
            "WHERE event_date IN ('2026-11-02', '2026-11-03')"
        )
    corrupted = lake_net_revenue(lake)
    # 11-02 has 3 rollup rows (org_a FR refund, org_a DE and org_b US purchases), 11-03 one
    # (org_c IN credit); every row now carries 1,000 of gross billed on top of its true net.
    assert corrupted["2026-11-02"] == Decimal("-6.00") + 3 * 1000
    assert corrupted["2026-11-03"] == Decimal("-1.20") + 1000

    # Rebuild only 2026-11-03.
    run(
        "dbt",
        "run",
        "--select",
        "core_metrics_daily_revenue",
        "--event-time-start",
        "2026-11-03",
        "--event-time-end",
        "2026-11-04",
        data_dir=lake,
    )
    after = lake_net_revenue(lake)

    assert after["2026-11-03"] == EXPECTED_DAILY_NR["2026-11-03"], "the rebuilt day is restored"
    assert after["2026-11-02"] == corrupted["2026-11-02"], "the other corrupted day isn't touched"
    assert after["2026-11-01"] == EXPECTED_DAILY_NR["2026-11-01"], (
        "untouched days keep their values"
    )

    # Put the lake back for any later tests.
    run("dbt", "build", "--full-refresh", *HISTORY_WINDOW, data_dir=lake)
    assert lake_net_revenue(lake) == EXPECTED_DAILY_NR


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
                    con.sql("SELECT sum(gross_billed_eur) FROM lake.core_metrics.daily_revenue").fetchall()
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


@pytest.mark.parametrize("accounts", [1, 10])
def test_a_small_lake_without_rows_in_some_daily_tables_builds(tmp_path, accounts):
    """`make lake ACCOUNTS=N` for a tiny N: generate, load raw, build every layer.

    A disputed payment needs a card payment (1%) and 7+ days, so 1 or 10 accounts over 20 days
    have no chargebacks: `raw.chargebacks` must still exist (empty) and the build must pass.
    """
    env = {**os.environ, "METRICS_DATA_DIR": str(tmp_path)}
    for script, args in [
        (
            "packages/generator/landing.py",
            ["generate", "--accounts", str(accounts), "--days", "20"]
            + ["--as-of", "2026-11-20", "--seed", "42"],
        ),
        ("packages/orchestration/raw_loader.py", ["load-all"]),
    ]:
        subprocess.run(
            [sys.executable, str(ROOT / script), *args], env=env, check=True, capture_output=True
        )
    run(
        "dbt",
        "build",
        "--full-refresh",
        "--event-time-start",
        "2026-11-01",
        "--event-time-end",
        "2026-11-21",
        data_dir=tmp_path,
    )
    with connect(tmp_path) as con:
        counts = {
            t: con.sql(f"SELECT count(*) FROM lake.{t}").fetchone()[0]
            for t in ["raw.chargebacks", "base.chargebacks", "base.accounts"]
        }
    assert counts == {"raw.chargebacks": 0, "base.chargebacks": 0, "base.accounts": accounts}

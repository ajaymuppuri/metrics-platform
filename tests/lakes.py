"""Shared lake helpers for the test files: the hand-worked revenue values, landing the
revenue and experiment fixtures, running dbt and mf against a lake, and connecting to it.

Not a test file (pytest collects only test_*.py): every test file imports what it needs from
here, e.g. `from lakes import run, connect`.
"""

from __future__ import annotations

import os
import subprocess
import sys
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


# What the experiment tests read: the app's two base tables, the table and the time spine the
# experiment metrics use, and base.invoice_lines (to see the revenue fixture landed too).
# Building only these, not every revenue model and its tests, keeps the experiment lakes quick.
# `--indirect-selection cautious` runs only the tests whose models are all selected: the
# relationships tests from base.invoice_lines to the other revenue tables run in the revenue
# lakes instead.
EXPERIMENT_MODELS = (
    "base_exposures",
    "base_conversions",
    "core_metrics_experiment_visitors",
    "core_metrics_metricflow_time_spine",
    "base_invoice_lines",
)


def build_experiment_lake(data_dir: Path) -> Path:
    """The experiment fixture landed with the revenue fixture, loaded into raw, and
    EXPERIMENT_MODELS built with their tests over EXPERIMENT_WINDOW."""
    write_experiment_landing_and_load_raw(data_dir)
    run("dbt", "build", "--full-refresh", "--select", *EXPERIMENT_MODELS,
        "--indirect-selection", "cautious", *EXPERIMENT_WINDOW, data_dir=data_dir)  # fmt: skip
    return data_dir

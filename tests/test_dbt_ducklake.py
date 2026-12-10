"""Spike: prove dbt, DuckLake (SQLite catalog) and MetricFlow work together.

Builds the spike project into a temporary lake and checks the four claims from
docs/ROADMAP.md, PR 1:

1. `dbt build` writes a DuckLake table partitioned by event_date.
2. Rebuilding one day leaves the other days untouched.
3. MetricFlow returns the same numbers as hand-written SQL.
4. Another process can read the lake while dbt writes to it.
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
TRANSFORM = ROOT / "transform"
SEED = TRANSFORM / "seeds" / "spike_events.csv"
BIN = Path(sys.executable).parent
DATES = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]


def run(tool: str, *args: str, data_dir: Path, check: bool = True) -> subprocess.CompletedProcess:
    """Run dbt or mf from the dbt project folder against the given lake."""
    env = {
        **os.environ,
        "METRICS_DATA_DIR": str(data_dir),
        "DBT_PROFILES_DIR": str(TRANSFORM),
        "DO_NOT_TRACK": "1",
    }
    result = subprocess.run(
        [str(BIN / tool), *args],
        cwd=TRANSFORM,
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
            "SELECT event_date::varchar, plan_tier, revenue_eur FROM lake.spike.spike_daily_revenue"
        ).fetchall()
    return {(d, t): v for d, t, v in rows}


def expected_daily_totals() -> dict[str, Decimal]:
    """Hand-written SQL over the seed file, independent of dbt and the lake."""
    rows = duckdb.sql(
        f"SELECT event_date::varchar, sum(amount_eur::decimal(18, 2)) "
        f"FROM read_csv('{SEED}') GROUP BY 1"
    ).fetchall()
    return dict(rows)


@pytest.fixture(scope="module")
def lake(tmp_path_factory) -> Path:
    data_dir = tmp_path_factory.mktemp("data")
    run("dbt", "build", "--full-refresh", data_dir=data_dir)
    return data_dir


def test_build_writes_table_partitioned_by_event_date(lake: Path):
    table_dir = lake / "lake" / "spike" / "spike_daily_revenue"
    partitions = sorted(p.name for p in table_dir.iterdir() if p.is_dir())
    assert partitions == [f"event_date={d}" for d in DATES]
    for partition in partitions:
        assert list((table_dir / partition).glob("*.parquet")), f"no Parquet files in {partition}"


def test_metricflow_matches_hand_written_sql(lake: Path, tmp_path: Path):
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
    assert from_mf == expected_daily_totals()


def test_rebuilding_one_day_leaves_other_days_untouched(lake: Path):
    before = lake_revenue(lake)

    # Corrupt two days directly in the lake.
    with connect(lake, read_only=False) as con:
        con.sql(
            "UPDATE lake.spike.spike_daily_revenue SET revenue_eur = -1 "
            "WHERE event_date IN ('2026-11-02', '2026-11-03')"
        )

    # Rebuild only 2026-11-03.
    run(
        "dbt",
        "run",
        "--select",
        "spike_daily_revenue",
        "--event-time-start",
        "2026-11-03",
        "--event-time-end",
        "2026-11-04",
        data_dir=lake,
    )
    after = lake_revenue(lake)

    for (day, tier), value in before.items():
        if day == "2026-11-03":
            assert after[(day, tier)] == value, "the rebuilt day should be restored"
        elif day == "2026-11-02":
            assert after[(day, tier)] == Decimal("-1.00"), (
                "the other corrupted day must not be touched"
            )
        else:
            assert after[(day, tier)] == value, "untouched days must keep their values"

    # Put the lake back for any later tests.
    run("dbt", "build", "--full-refresh", data_dir=lake)
    assert lake_revenue(lake) == before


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
                    con.sql("SELECT sum(revenue_eur) FROM lake.spike.spike_daily_revenue").fetchall()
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
        run("dbt", "build", "--full-refresh", data_dir=lake)
    finally:
        (tmp_path / "stop").touch()
        out, _ = proc.communicate(timeout=60)
    ok, failed, errors = out.split(" ", 2)
    assert int(ok) > 0, "the reader never got a result"
    assert int(failed) == 0, f"reads failed while dbt was writing: {errors}"


def test_metricflow_validates_semantic_layer_against_the_lake(lake: Path):
    result = run("mf", "validate-configs", data_dir=lake)
    assert "ERRORS: 0" in result.stdout + result.stderr

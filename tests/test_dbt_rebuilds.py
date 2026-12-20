"""dbt writing to a DuckLake lake that already holds the revenue fixture (claims 2 and 4 of
test_dbt_ducklake.py):

2. Rebuilding one day leaves the other days untouched.
4. Another process can read the lake while dbt writes to it.

Both write, so the file builds its own lake (not the shared `starting_history`), and each
test leaves it holding EXPECTED_DAILY_NR again.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from decimal import Decimal
from pathlib import Path

import pytest
from lakes import (
    EXPECTED_DAILY_NR,
    HISTORY_WINDOW,
    connect,
    lake_net_revenue,
    run,
    write_landing_and_load_raw,
)


@pytest.fixture(scope="module")
def lake(tmp_path_factory) -> Path:
    """The revenue fixture landed, loaded into raw, and built."""
    data_dir = tmp_path_factory.mktemp("data")
    write_landing_and_load_raw(data_dir)
    run("dbt", "build", "--full-refresh", *HISTORY_WINDOW, data_dir=data_dir)
    return data_dir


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

    # Put the lake back for the next test: rebuild what was corrupted (11-02 and 11-03).
    run(
        "dbt",
        "run",
        "--select",
        "core_metrics_daily_revenue",
        "--event-time-start",
        "2026-11-02",
        "--event-time-end",
        "2026-11-04",
        data_dir=lake,
    )
    assert lake_net_revenue(lake) == EXPECTED_DAILY_NR


def test_another_process_can_read_while_dbt_writes(lake: Path, tmp_path: Path):
    """The reader opens the lake, sums daily_revenue and notes the snapshot it saw, over and
    over until dbt is done. dbt rewrites revenue_events, daily_revenue and
    presentation.daily_revenue (a full refresh, one commit per table and day), so a reader
    running during the write sees more than one snapshot."""
    reader = tmp_path / "reader.py"
    reader.write_text(
        textwrap.dedent(
            f"""
            import duckdb, time
            ok = failed = 0
            errors = set()
            snapshots = set()
            deadline = time.time() + 120
            while time.time() < deadline:
                try:
                    con = duckdb.connect()
                    con.sql("ATTACH 'ducklake:sqlite:{lake}/catalog.sqlite' AS lake "
                            "(DATA_PATH '{lake}/lake/', READ_ONLY)")
                    con.sql("SELECT sum(gross_billed_eur) FROM lake.core_metrics.daily_revenue").fetchall()
                    snapshots.add(con.sql("FROM lake.current_snapshot()").fetchone()[0])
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
            print(ok, failed, len(snapshots), sorted(errors))
            """
        )
    )
    proc = subprocess.Popen([sys.executable, str(reader)], stdout=subprocess.PIPE, text=True)
    try:
        run("dbt", "build", "--full-refresh", "--select", "core_metrics_revenue_events+",
            *HISTORY_WINDOW, data_dir=lake)  # fmt: skip
    finally:
        (tmp_path / "stop").touch()
        out, _ = proc.communicate(timeout=60)
    ok, failed, snapshots, errors = out.split(" ", 3)
    assert int(ok) > 0, "the reader never got a result"
    assert int(failed) == 0, f"reads failed while dbt was writing: {errors}"
    assert int(snapshots) > 1, f"the reader never overlapped a write ({ok} reads)"
    assert lake_net_revenue(lake) == EXPECTED_DAILY_NR

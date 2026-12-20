"""`make lake ACCOUNTS=N` for a tiny N: a small generated history builds through every layer.

Its own file so pytest-xdist (`--dist loadfile`) runs it beside test_dbt_ducklake.py and
test_dbt_rebuilds.py instead of after them: it builds 8 days of every model.
"""

import os
import subprocess
import sys

from lakes import ROOT, connect, run


def test_a_small_lake_without_rows_in_some_daily_tables_builds(tmp_path):
    """`make lake ACCOUNTS=N` for a tiny N: generate, load raw, build every layer.

    A disputed payment needs a card payment (1%) and 7+ days, so 1 account over 8 days has no
    chargebacks: `raw.chargebacks` must still exist (empty) and the build must pass.
    """
    accounts = 1
    env = {**os.environ, "METRICS_DATA_DIR": str(tmp_path)}
    for script, args in [
        (
            "packages/generator/landing.py",
            ["generate", "--accounts", str(accounts), "--days", "8"]
            + ["--as-of", "2026-11-08", "--seed", "42"],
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
        "2026-11-09",
        data_dir=tmp_path,
    )
    with connect(tmp_path) as con:
        counts = {
            t: con.sql(f"SELECT count(*) FROM lake.{t}").fetchone()[0]
            for t in ["raw.chargebacks", "base.chargebacks", "base.accounts"]
        }
    assert counts == {"raw.chargebacks": 0, "base.chargebacks": 0, "base.accounts": accounts}

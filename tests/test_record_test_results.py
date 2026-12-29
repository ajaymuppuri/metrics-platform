"""checks.test_results (ADR-0013): every dbt build adds the result of each of its data tests."""

import datetime as dt

import pytest
from lakes import HISTORY_WINDOW, connect, run, write_landing_and_load_raw

DAY = ("--event-time-start", "2026-11-02", "--event-time-end", "2026-11-03")
AMOUNTS = {
    f"core_metrics.{table}": f"net_revenue_matches_raw_{table}"
    for table in ("revenue_events", "daily_revenue")
}


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> list[list[dict]]:
    """The rows of three builds: a good one, one of a single day, and one with a wrong rate."""
    lake = tmp_path_factory.mktemp("lake")
    write_landing_and_load_raw(lake)
    build = ("dbt", "build", "--select", "+core_metrics_daily_revenue")
    run(*build, *HISTORY_WINDOW, data_dir=lake)
    run("dbt", "build", "--select", "core_metrics_daily_revenue", *DAY, data_dir=lake)
    with connect(lake, read_only=False) as con:
        con.sql("DELETE FROM lake.raw.fx_rates WHERE event_date = '2026-11-03'")
    assert run(*build, *HISTORY_WINDOW, data_dir=lake, check=False).returncode != 0
    with connect(lake) as con:
        rows = con.sql("SELECT * FROM lake.checks.test_results ORDER BY run_at")
        rows = [dict(zip(rows.columns, row, strict=True)) for row in rows.fetchall()]
    ids = list(dict.fromkeys(row["run_id"] for row in rows))
    return [[row for row in rows if row["run_id"] == run_id] for run_id in ids]


def test_each_build_adds_a_row_per_data_test(runs):
    good, one_day, bad = runs
    assert {row["status"] for row in good + one_day} == {"pass"}
    # daily_revenue has 18 data tests (test_orchestration.py counts them)
    assert len(one_day) == 18
    assert {row["table_name"] for row in one_day} == {"core_metrics.daily_revenue"}
    # A build that failed has a row for every test too, also for those that didn't run.
    assert {row["check_name"] for row in bad} == {row["check_name"] for row in good}
    assert len(good) == len({row["check_name"] for row in good})
    assert good[0]["run_at"] < one_day[0]["run_at"] < bad[0]["run_at"]


def test_only_the_check_of_the_built_days_has_days(runs):
    good, one_day, _ = runs
    for rows, first, before in (
        (good, dt.date(2026, 11, 1), dt.date(2026, 11, 6)),
        (one_day, dt.date(2026, 11, 2), dt.date(2026, 11, 3)),
    ):
        for row in rows:
            amounts = row["check_name"] in AMOUNTS.values()
            assert (row["from_day"], row["before_day"]) == (
                (first, before) if amounts else (None, None)
            )


def test_a_failed_check_and_the_ones_it_stopped(runs):
    # Without a rate for 11-03, a5's credit has no amount in EUR.
    status = {(row["table_name"], row["check_name"]): row for row in runs[2]}
    failed = {key[1]: row["failures"] for key, row in status.items() if row["status"] == "fail"}
    assert failed == {
        "not_null_core_metrics_revenue_events_amount_eur": 1,
        "not_null_core_metrics_revenue_events_eur_per_unit": 1,
    }
    # daily_revenue wasn't built from it, so nothing is known about it.
    daily = {row["status"] for row in runs[2] if row["table_name"] == "core_metrics.daily_revenue"}
    assert daily == {"skipped"}

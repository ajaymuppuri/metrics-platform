"""The second calculation of net revenue, from raw (ADR-0012): it passes on the revenue fixture,
and it fails on the day, country and plan where a table is wrong.

That it passes on a good lake is also pinned by every other test that builds the revenue tables,
as the check runs in their builds.
"""

import re

import pytest
from lakes import HISTORY_WINDOW, connect, run, write_landing_and_load_raw


@pytest.fixture(scope="module")
def lake(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("lake")
    write_landing_and_load_raw(data_dir)
    run("dbt", "build", "--select", "+core_metrics_daily_revenue", *HISTORY_WINDOW,
        data_dir=data_dir)  # fmt: skip
    return data_dir


def differences(lake, table: str, *window: str) -> int:
    """How many days, countries and plans of `table` differ from raw."""
    # `build`, as Dagster runs it: `dbt test` doesn't take a window of days
    check = f"net_revenue_matches_raw_{table}"
    result = run("dbt", "build", "--select", check, *window, data_dir=lake, check=False)
    [(passed, count)] = re.findall(rf"(PASS|FAIL (\d+)) {check}", result.stdout)
    return 0 if passed == "PASS" else int(count)


@pytest.mark.parametrize(
    ("table", "column", "wrong", "where", "count"),
    [
        # a3's purchase, 23.00 EUR on 11-02 (US, pro), one cent too high
        (
            "daily_revenue",
            "purchases_eur",
            "23.01",
            "country_code = 'US' AND purchases_eur = 23",
            1,
        ),
        ("revenue_events", "amount_eur", "23.01", "event_id = 'purchase:pur_a3'", 1),
        # The day's total stays right, but the money is in the wrong country or plan: wrong where
        # it's missing and where it went
        ("daily_revenue", "country_code", "'IN'", "country_code = 'US' AND purchases_eur = 23", 2),
        ("revenue_events", "plan_tier", "'starter'", "event_id = 'purchase:pur_a3'", 2),
        # a row that should count and doesn't
        ("revenue_events", "counts_in_net_revenue", "false", "event_id = 'purchase:pur_a3'", 1),
    ],
)
def test_a_wrong_table_fails_on_its_own_day(lake, table, column, wrong, where, count):
    with connect(lake, read_only=False) as con:
        con.sql("USE lake.core_metrics")
        [(row, right)] = con.sql(f"SELECT rowid, {column} FROM {table} WHERE {where}").fetchall()
        con.sql(f"UPDATE {table} SET {column} = {wrong} WHERE rowid = {row}")
    try:
        assert differences(lake, table) == count
        # Dagster builds single days: only the build of this day looks at it.
        assert differences(lake, table, *day("2026-11-01")) == 0
        assert differences(lake, table, *day("2026-11-02")) == count
    finally:
        with connect(lake, read_only=False) as con:
            con.sql("USE lake.core_metrics")
            con.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", [right, row])


def day(date: str) -> tuple[str, ...]:
    end = f"{date[:-2]}{int(date[-2:]) + 1:02}"
    return "--event-time-start", date, "--event-time-end", end

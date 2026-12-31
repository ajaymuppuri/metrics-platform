"""core_metrics.subscription_days and ARR (ADR-0015) on the revenue fixture, and after a plan
change and a cancellation. Every value is worked out from the fixture's files: its six
subscriptions start on 11-01, and one USD is 0.90 / 0.92 / 0.95 EUR and one INR 0.011 / 0.0105 /
0.012 EUR on 11-01 / 11-02 / 11-03."""

import csv
from datetime import date
from decimal import Decimal

import pytest
from lakes import HISTORY_WINDOW, connect, run, write_landing_and_load_raw
from test_core_metrics_late import load_raw

D1, D2, D3 = (date(2026, 11, day) for day in (1, 2, 3))
D = Decimal


def arr(lake, tmp_path, *args: str) -> dict[tuple, Decimal]:
    """ARR as MetricFlow gives it, by the values it is grouped by."""
    out = tmp_path / "mf.csv"
    run("mf", "query", "--metrics", "annual_recurring_revenue", *args, "--csv", str(out),
        data_dir=lake)  # fmt: skip
    with out.open() as f:
        _, *found = csv.reader(f)
    return {tuple(value[:10] for value in row[:-1]): D(row[-1]) for row in found}


def test_a_subscription_has_its_yearly_list_price_each_day(starting_history):
    with connect(starting_history) as con:
        found = con.sql(
            "SELECT subscription_id, list(arr_eur ORDER BY event_date), bool_and(active), "
            "min(event_date), max(event_date) FROM lake.core_metrics.subscription_days "
            "GROUP BY 1 ORDER BY 1"
        ).fetchall()
    assert found == [
        ("sub_a1", [D("588.00")] * 3, True, D1, D3),  # 49.00 x 12
        ("sub_a2", [D("588.00")] * 3, True, D1, D3),
        # 59.00 x 12 = 708 USD: x 0.90, x 0.92, x 0.95
        ("sub_a3", [D("637.20"), D("651.36"), D("672.60")], True, D1, D3),
        ("sub_a4", [D("637.20"), D("651.36"), D("672.60")], True, D1, D3),
        # 799.00 x 12 = 9,588 INR: x 0.011 = 105.468, x 0.0105 = 100.674, x 0.012 = 115.056
        ("sub_a5", [D("105.47"), D("100.67"), D("115.06")], True, D1, D3),
        (
            "sub_a6",
            [D("4990.00")] * 3,
            True,
            D1,
            D3,
        ),  # yearly, as it is; its discount doesn't count
    ]


@pytest.mark.parametrize(
    "args, expected",
    [
        # 588 + 588 + 637.20 + 637.20 + 105.47 + 4,990; then the other two days in the same way
        (
            ("--group-by", "metric_time__day"),
            {("2026-11-01",): "7545.87", ("2026-11-02",): "7569.39", ("2026-11-03",): "7626.26"},
        ),
        # the last day, not the sum of the three
        ((), {(): "7626.26"}),
        (("--group-by", "metric_time__month"), {("2026-11-01",): "7626.26"}),
        (("--start-time", "2026-11-01", "--end-time", "2026-11-02"), {(): "7569.39"}),
        # a1, a2 and a6; a3 and a4; a5
        (
            ("--group-by", "subscription_day__org_id"),
            {("org_a",): "6166.00", ("org_b",): "1345.20", ("org_c",): "115.06"},
        ),
    ],
)
def test_a_period_gives_its_last_day(starting_history, tmp_path, args, expected):
    assert arr(starting_history, tmp_path, *args) == {k: D(v) for k, v in expected.items()}


def test_a_plan_change_and_a_cancellation(tmp_path):
    """On 11-02 a1 goes from pro monthly to enterprise yearly, on 11-03 a5 cancels."""
    header = "subscription_id,account_id,plan_id,started_date,cancelled_date,changed_date\n"
    changes = {
        "2026-11-02": "sub_a1,a1,pro_monthly_eur,2026-11-01,2026-11-02,2026-11-02\n"
        "sub_a1_2,a1,enterprise_annual_eur,2026-11-02,,2026-11-02\n",
        "2026-11-03": "sub_a5,a5,starter_monthly_inr,2026-11-01,2026-11-03,2026-11-03\n",
    }
    write_landing_and_load_raw(tmp_path)
    for day, lines in changes.items():
        folder = tmp_path / "landing" / "subscriptions" / f"event_date={day}"
        folder.mkdir(exist_ok=True)
        (folder / "batch-0002.csv").write_text(header + lines)
    load_raw(tmp_path, "subscriptions")
    run("dbt", "build", "--select", "+core_metrics_subscription_days",
        "core_metrics_metricflow_time_spine", "--indirect-selection", "cautious",
        *HISTORY_WINDOW, data_dir=tmp_path)  # fmt: skip

    # 11-01 as without the changes. 11-02: a1 only with the new plan, 4,990, so
    # 4,990 + 588 + 651.36 x 2 + 100.67 + 4,990. 11-03: 4,990 + 588 + 672.60 x 2 + 0 + 4,990.
    assert arr(tmp_path, tmp_path, "--group-by", "metric_time__day") == {
        ("2026-11-01",): D("7545.87"),
        ("2026-11-02",): D("11971.39"),
        ("2026-11-03",): D("11913.20"),
    }
    # The only starter plan has ended: 0, not the 100.67 of the day before.
    where = "{{ Dimension('subscription_day__plan_tier') }} = 'starter'"
    assert arr(tmp_path, tmp_path, "--where", where) == {(): D(0)}


def test_a_missing_rate_fails_the_build(tmp_path):
    """Without the dollar's rate of 11-03, a3 and a4 have no ARR that day. Leaving them out would
    give a total that is too low without anyone noticing."""
    write_landing_and_load_raw(tmp_path)
    with connect(tmp_path, read_only=False) as con:
        con.sql(
            "DELETE FROM lake.raw.fx_rates "
            "WHERE event_date = DATE '2026-11-03' AND upper(trim(currency)) = 'USD'"
        )
    build = run("dbt", "build", "--select", "+core_metrics_subscription_days",
                "--indirect-selection", "cautious", *HISTORY_WINDOW, data_dir=tmp_path,
                check=False)  # fmt: skip
    assert build.returncode != 0
    assert "not_null_core_metrics_subscription_days_arr_eur" in build.stdout
    with connect(tmp_path) as con:
        missing = con.sql(
            "SELECT subscription_id, event_date FROM lake.core_metrics.subscription_days "
            "WHERE arr_eur IS NULL ORDER BY 1"
        ).fetchall()
    assert missing == [("sub_a3", D3), ("sub_a4", D3)]

"""Product use and releases (ADR-0014) on the revenue fixture: core_metrics.product_events and
product_changes, and the two product metrics. Every value is worked out from the fixture's files."""

import csv
from datetime import date, datetime

import pytest
from lakes import connect, run

ACC_A1 = ("a1", "org_a", "Acme Europe GmbH", "DE", "DACH", "pro")
ACC_A3 = ("a3", "org_b", "Acme Americas Inc.", "US", "North America", "pro")
ACC_A4 = ("a4", "org_b", "Acme Americas Inc.", "DE", "DACH", "pro")  # cross-border


def rows(lake, sql: str) -> list[tuple]:
    with connect(lake) as con:
        return con.sql(sql).fetchall()


def test_every_event_has_its_account_and_that_days_plan(starting_history):
    d1, d2 = date(2026, 11, 1), date(2026, 11, 2)
    assert rows(
        starting_history,
        "SELECT event_id, event_date, event_time, event_type, page, element, account_id, org_id, "
        "org_name, country_code, region, plan_tier FROM lake.core_metrics.product_events ORDER BY 1",
    ) == [
        ("pe_1", d1, datetime(2026, 11, 1, 9), "page_view", "dashboard", "none", *ACC_A1),
        ("pe_2", d2, datetime(2026, 11, 2, 10), "page_view", "add_ons", "none", *ACC_A1),
        # landed as " Add_ons" and "Buy"
        ("pe_3", d2, datetime(2026, 11, 2, 10, 0, 30), "click", "add_ons", "buy", *ACC_A1),
        ("pe_4", d2, datetime(2026, 11, 2, 18), "page_view", "add_ons", "none", *ACC_A3),
        ("pe_5", d2, datetime(2026, 11, 2, 18, 1), "click", "add_ons", "buy", *ACC_A3),
        # sent twice: batch 1 has the page dashboard, batch 2 add_ons, which wins
        ("pe_6", d2, datetime(2026, 11, 2, 23, 59, 59), "page_view", "add_ons", "none", *ACC_A4),
    ]


def test_a_purchase_and_its_click_share_every_breakdown(starting_history):
    """Both tables describe the account in the same way, so their metrics can be compared."""
    shared = "event_date, account_id, org_id, org_name, country_code, region, plan_tier"
    clicks = rows(
        starting_history,
        f"SELECT {shared} FROM lake.core_metrics.product_events "
        "WHERE event_type = 'click' ORDER BY ALL",
    )
    assert len(clicks) == 2
    assert clicks == rows(
        starting_history,
        f"SELECT {shared} FROM lake.core_metrics.revenue_events "
        "WHERE event_type = 'purchase' ORDER BY ALL",
    )


def test_a_release_names_the_unit_that_got_it_or_all(starting_history):
    day = date(2026, 11, 2)
    assert rows(
        starting_history,
        "SELECT change_id, event_date, page, org_id, org_name, description "
        "FROM lake.core_metrics.product_changes ORDER BY 1",
    ) == [
        ("chg_1", day, "add_ons", "org_a", "Acme Europe GmbH", "New price table"),
        ("chg_2", day, "dashboard", "all", "all", "Dark mode"),
    ]


@pytest.mark.parametrize(
    "group_by, expected",
    [
        # 11-01: pe_1. 11-02: views pe_2, pe_4 and pe_6, clicks pe_3 and pe_5
        ("metric_time__day", {"2026-11-01": ("1", "0"), "2026-11-02": ("3", "2")}),
        # views pe_1, pe_2 and click pe_3; views pe_4, pe_6 and click pe_5
        (
            "product_event__org_name",
            {"Acme Europe GmbH": ("2", "1"), "Acme Americas Inc.": ("2", "1")},
        ),
        ("product_event__page", {"dashboard": ("1", "0"), "add_ons": ("3", "2")}),
        ("product_event__element", {"none": ("4", "0"), "buy": ("0", "2")}),
    ],
)
def test_the_metrics_count_views_and_clicks(starting_history, tmp_path, group_by, expected):
    out = tmp_path / "mf.csv"
    run("mf", "query", "--metrics", "product_page_views,product_clicks", "--group-by", group_by,
        "--csv", str(out), data_dir=starting_history)  # fmt: skip
    with out.open() as f:
        found = {
            row[group_by][:10] if "day" in group_by else row[group_by]: (
                row["product_page_views"],
                row["product_clicks"],
            )
            for row in csv.DictReader(f)
        }
    assert found == expected

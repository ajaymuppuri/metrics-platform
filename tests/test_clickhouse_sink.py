"""ClickHouse sink: core_metrics tables copied from the lake, one day at a time (issue #22).

Takes the starting history (examples/landing) built into the shared lake, then copies it into
a throwaway ClickHouse database with packages/orchestration/clickhouse_sink.py and through
the Dagster asset. Expected values are the hand-worked ones from test_dbt_ducklake.py.

Needs a ClickHouse server (see conftest.py): skipped locally without one, required in CI.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from dagster import DagsterInstance, materialize
from test_dbt_ducklake import (
    DATES,
    EXPECTED_BY_DAY_AND_TIER,
    EXPECTED_DAILY_TOTALS,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages" / "orchestration"))

import clickhouse_sink

TABLE = "spike_daily_revenue"
NOV_2, NOV_3, NOV_6 = date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 6)


@pytest.fixture(scope="module")
def lake(ch, starting_history: Path) -> Path:
    """The shared starting-history lake (conftest.py), read-only: the sink only reads it.
    Asks for `ch` first, so there's no dbt build when the tests are skipped anyway."""
    return starting_history


@pytest.fixture(autouse=True)
def sink_settings(lake, ch_database, monkeypatch) -> str:
    """Point the sink at the test lake and a throwaway ClickHouse database."""
    monkeypatch.setenv("METRICS_DATA_DIR", str(lake))
    monkeypatch.setenv("CLICKHOUSE_DATABASE", ch_database)
    return ch_database


def copy_all(ch) -> None:
    for day in DATES:
        clickhouse_sink.copy_day(ch, TABLE, date.fromisoformat(day))


def in_clickhouse(ch, db: str) -> dict[tuple[str, str], Decimal]:
    rows = ch.query(f"SELECT event_date, plan_tier, revenue_eur FROM {db}.{TABLE}").result_rows
    return {(d.isoformat(), tier): value for d, tier, value in rows}


def rows_on(ch, db: str, day: date) -> int:
    return ch.query(
        f"SELECT count() FROM {db}.{TABLE} WHERE event_date = {{d:Date}}", parameters={"d": day}
    ).result_rows[0][0]


def tamper(ch, db: str, day: date) -> None:
    """Add a row the lake doesn't have."""
    ch.insert(
        TABLE,
        [(day, "tampered", Decimal("1000.00"), 1)],
        column_names=["event_date", "plan_tier", "revenue_eur", "events"],
        database=db,
    )


def test_copying_every_day_gives_the_hand_worked_values(ch, sink_settings):
    db = sink_settings
    copy_all(ch)

    assert in_clickhouse(ch, db) == EXPECTED_BY_DAY_AND_TIER  # 13 rows: 2 + 3 + 3 + 2 + 3 tiers
    daily = ch.query(
        f"SELECT event_date, sum(revenue_eur) FROM {db}.{TABLE} GROUP BY event_date"
    ).result_rows
    assert {d.isoformat(): total for d, total in daily} == EXPECTED_DAILY_TOTALS


def test_copying_one_day_leaves_the_other_days_alone(ch, sink_settings):
    db = sink_settings
    copy_all(ch)
    tamper(ch, db, NOV_2)
    tamper(ch, db, NOV_3)

    clickhouse_sink.copy_day(ch, TABLE, NOV_3)

    assert rows_on(ch, db, NOV_3) == 3  # restored: starter, pro, enterprise
    assert rows_on(ch, db, NOV_2) == 4  # 3 + the tampered row: not touched
    assert clickhouse_sink.check_day(ch, TABLE, NOV_3) == []


def test_copying_a_day_twice_adds_nothing(ch, sink_settings):
    db = sink_settings
    assert clickhouse_sink.copy_day(ch, TABLE, NOV_2) == 3
    assert clickhouse_sink.copy_day(ch, TABLE, NOV_2) == 3
    assert rows_on(ch, db, NOV_2) == 3


def test_a_day_without_rows_in_the_lake_is_emptied(ch, sink_settings):
    db = sink_settings
    clickhouse_sink.ensure_tables(ch, TABLE)
    tamper(ch, db, NOV_6)  # the starting history ends on 2026-11-05

    assert clickhouse_sink.copy_day(ch, TABLE, NOV_6) == 0
    assert rows_on(ch, db, NOV_6) == 0
    assert clickhouse_sink.check_day(ch, TABLE, NOV_6) == []


def test_check_matches_after_a_copy_and_reports_a_difference(ch, sink_settings):
    db = sink_settings
    copy_all(ch)
    for day in DATES:
        assert clickhouse_sink.check_day(ch, TABLE, date.fromisoformat(day)) == [], day

    tamper(ch, db, NOV_2)
    assert clickhouse_sink.check_day(ch, TABLE, NOV_2) == ["2026-11-02: rows lake 3, ClickHouse 4"]


def test_the_dagster_asset_copies_its_days_and_its_check_passes(ch, sink_settings, monkeypatch):
    db = sink_settings
    monkeypatch.setenv("CLICKHOUSE_ENABLED", "1")
    spec = importlib.util.spec_from_file_location(
        "definitions", ROOT / "packages" / "orchestration" / "definitions.py"
    )
    defs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(defs)
    # One copy asset per core_metrics table: pick the spike's by key.
    [asset] = [
        a
        for a in defs.defs.assets
        if any(k.path == ["clickhouse", "core_metrics", TABLE] for k in a.keys)
    ]

    with DagsterInstance.ephemeral() as instance:
        result = materialize(
            [asset],
            instance=instance,
            tags={
                "dagster/asset_partition_range_start": "2026-11-01",
                "dagster/asset_partition_range_end": "2026-11-05",
            },
        )
    assert result.success
    [check] = result.get_asset_check_evaluations()
    assert (check.check_name, check.passed) == ("matches_lake", True)
    assert in_clickhouse(ch, db) == EXPECTED_BY_DAY_AND_TIER


# -- The revenue tables (issue #32): the DDL runs and the copy matches the lake -------------
# The starting-history lake also holds the hand-written revenue fixture (tests/fixtures/revenue/),
# whose events fall on 2026-11-01..03.
REVENUE_DAYS = [date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 3)]


def revenue_events_values(ch, db: str) -> None:
    rows = ch.query(
        f"SELECT event_date, sumIf(amount_eur, counts_in_net_revenue), count() "
        f"FROM {db}.revenue_events GROUP BY event_date ORDER BY event_date"
    ).result_rows
    # NR per day, from the fixture (see tests/test_core_metrics.py):
    #   11-01: org_a DE 4,530.20 (4,550.20 - 20.00 purchase on 11-02) + org_a FR 49.00
    #          + org_b DE 53.10 + org_b US 0.00 (53.10 - 53.10 lost chargeback, filed on the
    #          payment date) + org_c IN 8.79 (799 INR x 0.011) = 4,641.09; 17 rows
    #   11-02: purchases 20.00 + 23.00 (25.00 USD x 0.92) - refund 49.00 = -6.00; 5 rows
    #   11-03: credit -100 INR x 0.012 = -1.20; 1 row
    #   total 4,633.89 over 17 + 5 + 1 = 23 rows
    assert [(d.isoformat(), nr, n) for d, nr, n in rows] == [
        ("2026-11-01", Decimal("4641.09"), 17),
        ("2026-11-02", Decimal("-6.00"), 5),
        ("2026-11-03", Decimal("-1.20"), 1),
    ]
    assert sum(nr for _, nr, _ in rows) == Decimal("4633.89")


def daily_revenue_values(ch, db: str) -> None:
    # org_a in Germany over the three days (a1 and a6): gross billed 49.00 + 4,990.00 = 5,039.00,
    # purchases 20.00, discounts 9.80 + 499.00 = 508.80 (stored positive; credits, refunds and
    # lost chargebacks are 0.00 here): NR = 5,039.00 + 20.00 - 508.80 = 4,550.20
    [(nr,)] = ch.query(
        f"SELECT sum(gross_billed_eur + purchases_eur - discounts_eur - credits_eur "
        f"- refunds_eur - lost_chargebacks_eur) "
        f"FROM {db}.daily_revenue WHERE org_id = 'org_a' AND country_code = 'DE'"
    ).result_rows
    assert nr == Decimal("4550.20")


@pytest.mark.parametrize(
    ("table", "check_values"),
    [("revenue_events", revenue_events_values), ("daily_revenue", daily_revenue_values)],
)
def test_the_revenue_tables_copy_from_the_lake_and_hold_the_hand_worked_values(
    ch, sink_settings, table, check_values
):
    for day in REVENUE_DAYS:
        assert clickhouse_sink.copy_day(ch, table, day) > 0
        assert clickhouse_sink.check_day(ch, table, day) == [], day
    check_values(ch, sink_settings)

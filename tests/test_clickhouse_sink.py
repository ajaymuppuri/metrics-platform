"""ClickHouse sink: core_metrics tables copied from the lake, one day at a time (issue #22).

Builds the starting history (examples/landing) into a temporary lake, then copies it into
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
    run,
    write_landing_and_load_raw,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages" / "orchestration"))

import clickhouse_sink

TABLE = "spike_daily_revenue"
NOV_2, NOV_3, NOV_6 = date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 6)


@pytest.fixture(scope="module")
def lake(ch, tmp_path_factory) -> Path:
    """The starting history built through every layer. Asks for `ch` first, so there's no
    dbt build when the tests are going to be skipped anyway."""
    data_dir = tmp_path_factory.mktemp("data")
    write_landing_and_load_raw(data_dir)
    run("dbt", "build", "--full-refresh", data_dir=data_dir)
    return data_dir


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
    # dbt's assets definition has several keys, so look at .keys, not .key.
    [asset] = [a for a in defs.defs.assets if any(k.path[0] == "clickhouse" for k in a.keys)]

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

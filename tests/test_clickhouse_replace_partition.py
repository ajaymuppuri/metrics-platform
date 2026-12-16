"""The ClickHouse mechanics the core_metrics sink relies on (issues #21, #22).

The sink (issue #22) copies one day at a time: DuckDB reads that day from the lake as
Arrow, it is inserted into a staging table, and `REPLACE PARTITION` swaps the day into
the real table. These tests prove each step on a throwaway table shaped like a slimmed-down
`core_metrics.daily_revenue` (partitioned by day, ordered by the dimensions).

Needs a ClickHouse server (see conftest.py): skipped locally without one, required in CI.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import duckdb
import pytest
from clickhouse_connect.driver.exceptions import DatabaseError
from conftest import record_finding

COLUMNS = ["event_date", "plan_tier", "revenue_eur", "events"]
NOV_1, NOV_2, NOV_9 = date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 9)


def create_tables(ch, db: str) -> None:
    """The target table and its staging copy, as the sink will create them."""
    ch.command(
        f"""
        CREATE TABLE {db}.t (
            event_date  Date,
            plan_tier   LowCardinality(String),
            revenue_eur Decimal(18, 2),
            events      Int64
        ) ENGINE = MergeTree
        PARTITION BY event_date
        ORDER BY (event_date, plan_tier)
        """
    )
    # Same structure, engine and partition key: REPLACE PARTITION requires it.
    ch.command(f"CREATE TABLE {db}._stage_t AS {db}.t")


def insert(ch, db: str, table: str, rows: list[tuple]) -> None:
    ch.insert(table, rows, column_names=COLUMNS, database=db)


def rows(ch, db: str, table: str = "t") -> list[tuple]:
    return ch.query(
        f"SELECT {', '.join(COLUMNS)} FROM {db}.{table} ORDER BY event_date, plan_tier"
    ).result_rows


def replace_day(ch, db: str, day: date) -> None:
    ch.command(f"ALTER TABLE {db}.t REPLACE PARTITION '{day}' FROM {db}._stage_t")


def test_server_answers(ch):
    assert ch.command("SELECT 1") == 1
    assert ch.server_version  # recorded as a finding by the fixture


def test_arrow_from_duckdb_round_trips_exactly(ch, ch_database):
    db = ch_database
    create_tables(ch, db)
    # In DuckDB 1.5, .arrow() returns a RecordBatchReader; read_all() makes it a Table.
    arrow = (
        duckdb.sql(
            """
        SELECT * FROM (VALUES
            (DATE '2026-11-01', 'pro',     98.00::DECIMAL(18, 2), 2::BIGINT),
            (DATE '2026-11-01', 'starter', 10.00::DECIMAL(18, 2), 1::BIGINT)
        ) AS v(event_date, plan_tier, revenue_eur, events)
        """
        )
        .arrow()
        .read_all()
    )
    record_finding(
        f"DuckDB Arrow schema inserted: {arrow.schema.to_string().replace(chr(10), '; ')}"
    )

    ch.insert_arrow("_stage_t", arrow, database=db)
    replace_day(ch, db, NOV_1)

    assert rows(ch, db) == [
        (NOV_1, "pro", Decimal("98.00"), 2),
        (NOV_1, "starter", Decimal("10.00"), 1),
    ]
    assert list(ch.query(f"SELECT * FROM {db}.t LIMIT 0").column_names) == arrow.column_names


def test_replace_partition_swaps_exactly_one_day(ch, ch_database):
    db = ch_database
    create_tables(ch, db)
    insert(ch, db, "t", [(NOV_1, "pro", Decimal("98.00"), 2), (NOV_2, "pro", Decimal("-49.00"), 1)])
    insert(
        ch,
        db,
        "_stage_t",
        [(NOV_1, "pro", Decimal("49.00"), 1), (NOV_1, "starter", Decimal("10.00"), 1)],
    )

    replace_day(ch, db, NOV_1)

    assert rows(ch, db) == [
        (NOV_1, "pro", Decimal("49.00"), 1),  # Nov 1 is exactly the staged rows
        (NOV_1, "starter", Decimal("10.00"), 1),
        (NOV_2, "pro", Decimal("-49.00"), 1),  # Nov 2 untouched
    ]


def test_replacing_the_same_day_twice_adds_nothing(ch, ch_database):
    db = ch_database
    create_tables(ch, db)
    insert(ch, db, "t", [(NOV_2, "pro", Decimal("-49.00"), 1)])
    insert(
        ch,
        db,
        "_stage_t",
        [(NOV_1, "pro", Decimal("49.00"), 1), (NOV_1, "starter", Decimal("10.00"), 1)],
    )

    replace_day(ch, db, NOV_1)
    once = rows(ch, db)
    replace_day(ch, db, NOV_1)

    assert rows(ch, db) == once
    assert len(once) == 3  # 2 rows for Nov 1 + 1 for Nov 2, no duplicates


def test_staging_table_is_reusable_after_truncate(ch, ch_database):
    db = ch_database
    create_tables(ch, db)
    insert(ch, db, "_stage_t", [(NOV_1, "pro", Decimal("98.00"), 2)])
    replace_day(ch, db, NOV_1)

    ch.command(f"TRUNCATE TABLE {db}._stage_t")
    assert rows(ch, db, "_stage_t") == []
    insert(ch, db, "_stage_t", [(NOV_2, "enterprise", Decimal("499.00"), 1)])
    replace_day(ch, db, NOV_2)

    assert rows(ch, db) == [
        (NOV_1, "pro", Decimal("98.00"), 2),  # the earlier day is unaffected
        (NOV_2, "enterprise", Decimal("499.00"), 1),
    ]


# -- A day with no rows ---------------------------------------------------------
# When a day's rows all disappear from the lake, the sink must empty that day in
# ClickHouse too. Observed on ClickHouse 26.8 (CI, PR #23): REPLACE PARTITION refuses an
# empty source, and DROP PARTITION is safe on any day. So for a day with no rows the
# sink drops the partition instead of replacing it.


def test_dropping_a_partition_empties_one_day(ch, ch_database):
    db = ch_database
    create_tables(ch, db)
    insert(ch, db, "t", [(NOV_1, "pro", Decimal("98.00"), 2), (NOV_2, "pro", Decimal("-49.00"), 1)])

    ch.command(f"ALTER TABLE {db}.t DROP PARTITION '{NOV_2}'")

    assert rows(ch, db) == [(NOV_1, "pro", Decimal("98.00"), 2)]


def test_dropping_a_partition_that_does_not_exist_is_not_an_error(ch, ch_database):
    db = ch_database
    create_tables(ch, db)
    insert(ch, db, "t", [(NOV_1, "pro", Decimal("98.00"), 2)])

    ch.command(f"ALTER TABLE {db}.t DROP PARTITION '{NOV_9}'")  # no data that day

    assert rows(ch, db) == [(NOV_1, "pro", Decimal("98.00"), 2)]


def test_replace_partition_refuses_a_stage_without_that_day(ch, ch_database):
    """ClickHouse error 36 ("source table has no parts in partition"); nothing changes."""
    db = ch_database
    create_tables(ch, db)
    insert(ch, db, "t", [(NOV_1, "pro", Decimal("98.00"), 2), (NOV_2, "pro", Decimal("-49.00"), 1)])

    with pytest.raises(DatabaseError, match="Code: 36"):
        replace_day(ch, db, NOV_2)

    assert rows(ch, db) == [
        (NOV_1, "pro", Decimal("98.00"), 2),
        (NOV_2, "pro", Decimal("-49.00"), 1),  # the day is left as it was
    ]

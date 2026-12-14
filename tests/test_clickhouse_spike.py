"""Spike: the ClickHouse mechanics the core_metrics sink will rely on (issue #21).

The sink (issue #22) copies one day at a time: DuckDB reads that day from the lake as
Arrow, it is inserted into a staging table, and `REPLACE PARTITION` swaps the day into
the real table. These tests prove each step on a throwaway table with the structure
`core_metrics.spike_daily_revenue` will have, before any real code depends on it.

Needs a ClickHouse server (see conftest.py): skipped locally without one, required in CI.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import duckdb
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
# ClickHouse too. These record what each option does, so issue #22 can pick one.


def test_dropping_a_partition_empties_one_day(ch, ch_database):
    db = ch_database
    create_tables(ch, db)
    insert(ch, db, "t", [(NOV_1, "pro", Decimal("98.00"), 2), (NOV_2, "pro", Decimal("-49.00"), 1)])

    ch.command(f"ALTER TABLE {db}.t DROP PARTITION '{NOV_2}'")

    assert rows(ch, db) == [(NOV_1, "pro", Decimal("98.00"), 2)]


def test_dropping_a_partition_that_does_not_exist(ch, ch_database):
    """Probe: does DROP PARTITION raise for a day that has no data?"""
    db = ch_database
    create_tables(ch, db)
    insert(ch, db, "t", [(NOV_1, "pro", Decimal("98.00"), 2)])

    try:
        ch.command(f"ALTER TABLE {db}.t DROP PARTITION '{NOV_9}'")
        outcome = "no error"
    except Exception as e:  # noqa: BLE001 - recording what happens is the point
        outcome = f"raises {type(e).__name__}: {str(e).splitlines()[0][:200]}"
    record_finding(f"DROP PARTITION of a day with no data: {outcome}")

    assert rows(ch, db) == [(NOV_1, "pro", Decimal("98.00"), 2)]  # either way, nothing lost


def test_replace_partition_from_a_stage_without_that_day(ch, ch_database):
    """Probe: does REPLACE PARTITION from an empty stage empty the day, keep it, or raise?"""
    db = ch_database
    create_tables(ch, db)
    insert(ch, db, "t", [(NOV_1, "pro", Decimal("98.00"), 2), (NOV_2, "pro", Decimal("-49.00"), 1)])

    try:
        replace_day(ch, db, NOV_2)
        left = [r for r in rows(ch, db) if r[0] == NOV_2]
        outcome = "empties the day" if not left else "leaves the day unchanged"
    except Exception as e:  # noqa: BLE001 - recording what happens is the point
        outcome = f"raises {type(e).__name__}: {str(e).splitlines()[0][:200]}"
    record_finding(f"REPLACE PARTITION from a stage without that day: {outcome}")

    assert [r for r in rows(ch, db) if r[0] == NOV_1] == [(NOV_1, "pro", Decimal("98.00"), 2)]

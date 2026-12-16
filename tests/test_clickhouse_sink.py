"""ClickHouse sink: core_metrics tables copied from the lake, one day at a time (issue #22).

Takes the revenue fixture built into the shared lake, then copies it into a throwaway
ClickHouse database with packages/orchestration/clickhouse_sink.py and through the Dagster
asset. Expected values are the hand-worked ones from test_dbt_ducklake.py.

Needs a ClickHouse server (see conftest.py): skipped locally without one, required in CI.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from dagster import DagsterInstance, materialize
from test_dbt_ducklake import (
    DATES,
    EXPECTED_DAILY_NR,
    NR_FROM_ROLLUP,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages" / "orchestration"))

import clickhouse_sink

TABLE = "daily_revenue"
NOV_2, NOV_3, NOV_6 = date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 6)


@pytest.fixture(scope="module")
def lake(ch, starting_history: Path) -> Path:
    """The shared revenue lake (conftest.py), read-only: the sink only reads it.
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


def nr_by_day(ch, db: str) -> dict[str, Decimal]:
    rows = ch.query(
        f"SELECT event_date, sum({NR_FROM_ROLLUP}) FROM {db}.{TABLE} GROUP BY event_date"
    ).result_rows
    return {d.isoformat(): value for d, value in rows}


def rows_on(ch, db: str, day: date) -> int:
    return ch.query(
        f"SELECT count() FROM {db}.{TABLE} WHERE event_date = {{d:Date}}", parameters={"d": day}
    ).result_rows[0][0]


def tamper(ch, db: str, day: date) -> None:
    """Add a row the lake doesn't have (the other columns take their defaults)."""
    ch.insert(
        TABLE,
        [(day, "tampered", Decimal("1000.00"))],
        column_names=["event_date", "org_id", "gross_billed_eur"],
        database=db,
    )


def test_copying_every_day_gives_the_hand_worked_values(ch, sink_settings):
    db = sink_settings
    copy_all(ch)

    assert nr_by_day(ch, db) == EXPECTED_DAILY_NR
    # Rollup rows per day: 11-01 one per account (a1..a6 all differ in unit, country, plan,
    # method or currency); 11-02 org_a FR (refund), org_a DE (a1's purchase), org_b US (a3's);
    # 11-03 org_c IN (credit).
    assert [rows_on(ch, db, date.fromisoformat(day)) for day in DATES] == [6, 3, 1]


def test_copying_one_day_leaves_the_other_days_alone(ch, sink_settings):
    db = sink_settings
    copy_all(ch)
    tamper(ch, db, NOV_2)
    tamper(ch, db, NOV_3)

    clickhouse_sink.copy_day(ch, TABLE, NOV_3)

    assert rows_on(ch, db, NOV_3) == 1  # restored: org_c's credit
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
    tamper(ch, db, NOV_6)  # the fixture ends on 2026-11-03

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
    # One copy asset per core_metrics table: pick this table's by key.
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
                "dagster/asset_partition_range_end": "2026-11-03",
            },
        )
    assert result.success
    [check] = result.get_asset_check_evaluations()
    assert (check.check_name, check.passed) == ("matches_lake", True)
    assert nr_by_day(ch, db) == EXPECTED_DAILY_NR


# -- The revenue tables (issue #32): the DDL runs and the copy matches the lake -------------
# Both tables, from the lake built from the hand-written revenue fixture (tests/fixtures/revenue/),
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
    #          payment date) + org_c IN 8.79 (799 INR x 0.011) = 4,641.09; 18 rows (17 + a1's
    #          chargeback_won row: amount 0, so NR is unchanged)
    #   11-02: purchases 20.00 + 23.00 (25.00 USD x 0.92) - refund 49.00 = -6.00; 5 rows
    #   11-03: credit -100 INR x 0.012 = -1.20; 1 row
    #   total 4,633.89 over 18 + 5 + 1 = 24 rows
    assert [(d.isoformat(), nr, n) for d, nr, n in rows] == [
        ("2026-11-01", Decimal("4641.09"), 18),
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


# -- Example analyses (issue #34): every SQL block in docs/clickhouse-analysis.md runs --------
ANALYSIS_DOC = ROOT / "docs" / "clickhouse-analysis.md"


def analysis_queries() -> list[str]:
    """The ```sql blocks of the doc, without the trailing semicolon (the client adds FORMAT)."""
    blocks = re.findall(r"```sql\n(.*?)```", ANALYSIS_DOC.read_text(), flags=re.DOTALL)
    return [b.strip().rstrip(";") for b in blocks]


@pytest.fixture
def analysis(ch, sink_settings):
    """Copy the fixture days of both tables; return a runner for the doc's queries, which
    name tables `core_metrics.<table>`: the runner points them at the throwaway database."""
    for table in ("revenue_events", "daily_revenue"):
        for day in REVENUE_DAYS:
            clickhouse_sink.copy_day(ch, table, day)

    def run(index: int) -> list[dict]:
        result = ch.query(analysis_queries()[index].replace("core_metrics.", f"{sink_settings}."))
        return [dict(zip(result.column_names, row, strict=True)) for row in result.result_rows]

    return run


@pytest.mark.parametrize("index", range(6))
def test_every_analysis_query_runs_and_returns_rows(analysis, index):
    assert analysis(index)


def test_nr_for_org_a_in_germany_by_month_is_the_hand_worked_value(analysis):
    # See daily_revenue_values: 5,039.00 + 20.00 - 508.80 = 4,550.20, all in November
    assert [(r["month"].isoformat(), r["net_revenue_eur"]) for r in analysis(0)] == [
        ("2026-11-01", Decimal("4550.20"))
    ]


def test_the_chargeback_rate_for_the_us_is_the_hand_worked_value(analysis):
    # org_b US account a3: card payments pay_inv_a3 (11-01) and pay_pur_a3 (11-02) = 2; its
    # dispute is opened and lost = 1 and 1, none won; open = 1 - 0 - 1 = 0; lost 59.00 USD x 0.90
    # = 53.10 EUR (the dispute is filed on the payment date, 11-01). Rate 1 / 2 = 0.5
    [us] = [r for r in analysis(3) if (r["country_code"], r["payment_method"]) == ("US", "card")]
    assert (us["card_payments_n"], us["opened_n"], us["won_n"], us["lost_n"], us["open_n"]) == (
        2,
        1,
        0,
        1,
        0,
    )
    assert us["chargeback_rate"] == 0.5
    assert us["lost_eur"] == Decimal("53.10")
    # Germany, card: a1's pay_inv_a1 (11-01) and pay_pur_a1 (11-02), a4's pay_inv_a4 (11-01) = 3
    # card payments; a1's dispute opened (15.00 fee) and won, none lost; open = 1 - 1 - 0 = 0;
    # rate 1 / 3 = 0.3333
    [de] = [r for r in analysis(3) if (r["country_code"], r["payment_method"]) == ("DE", "card")]
    assert (de["card_payments_n"], de["opened_n"], de["won_n"], de["lost_n"], de["open_n"]) == (
        3,
        1,
        1,
        0,
        0,
    )
    assert de["chargeback_rate"] == 0.3333
    assert de["lost_eur"] == Decimal("0.00")


def test_the_enterprise_discount_share_is_the_hand_worked_value(analysis):
    # a6 enterprise annual: discount 499.00 of 4,990.00 gross billed = 0.1
    [enterprise] = [r for r in analysis(5) if r["plan_tier"] == "enterprise"]
    assert enterprise["discount_share"] == 0.1


def test_fx_effect_per_unit_is_the_hand_worked_value(analysis):
    # November NR per unit, local currency and EUR, effective rate = EUR / local:
    #   Acme Americas (USD): a3 + a4 gross 118.00, purchase 25.00, lost 59.00 -> 84.00 USD; EUR
    #     53.10 + 53.10 + 23.00 - 53.10 = 76.10; 76.10 / 84.00 = 0.905952
    #   Acme Europe (EUR): 4,550.20 (org_a DE) + 0.00 (FR: 49.00 invoice - 49.00 refund)
    #     = 4,550.20 in both columns; rate 1.0
    #   Acme India (INR): 799.00 - 100.00 credit = 699.00; EUR 8.79 - 1.20 = 7.59;
    #     7.59 / 699.00 = 0.010858
    got = {r["org_name"]: r for r in analysis(2)}
    assert {k: (v["currency"], v["net_revenue_local"], v["net_revenue_eur"], v["effective_eur_per_unit"])
            for k, v in got.items()} == {
        "Acme Americas Inc.": ("USD", Decimal("84.00"), Decimal("76.10"), 0.905952),
        "Acme Europe GmbH": ("EUR", Decimal("4550.20"), Decimal("4550.20"), 1.0),
        "Acme India Pvt. Ltd.": ("INR", Decimal("699.00"), Decimal("7.59"), 0.010858),
    }  # fmt: skip


def test_the_top_accounts_by_net_revenue_are_the_hand_worked_values(analysis):
    # a6 4,990.00 - 499.00 = 4,491.00; a1 49.00 - 9.80 + 20.00 = 59.20; a4 59.00 USD x 0.90 =
    # 53.10; a3 53.10 + 23.00 - 53.10 (lost) = 23.00; a5 7.59 (above); a2 49.00 - 49.00 = 0.00
    assert [(r["account_id"], r["net_revenue_eur"]) for r in analysis(4)] == [
        ("a6", Decimal("4491.00")), ("a1", Decimal("59.20")), ("a4", Decimal("53.10")),
        ("a3", Decimal("23.00")), ("a5", Decimal("7.59")), ("a2", Decimal("0.00")),
    ]  # fmt: skip

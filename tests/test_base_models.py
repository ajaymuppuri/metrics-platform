"""base models on the hand-written revenue fixture (tests/fixtures/revenue/, see its README).

Reads the shared starting_history lake (read-only): the fixture is loaded into raw and built
through every layer. Expected values are counted and worked out by hand from the fixture files;
raw keeps every landed row, base keeps one per key.
"""

import json
import os
import subprocess
import sys
from datetime import date
from decimal import Decimal

from lakes import ROOT, connect, dbt_target, run

# Rows per base table. raw has the same, except invoice_lines (7: a4's line was sent twice).
BASE_ROWS = {
    "organizations": 4,  # acme_group, org_a, org_b, org_c
    "countries": 4,  # DE, FR, US, IN
    "plans": 4,
    "accounts": 6,  # a1..a6
    "subscriptions": 6,  # sub_a1..sub_a6
    "fx_rates": 9,  # 3 currencies x 3 days
    "invoice_lines": 6,  # 7 landed - 1 re-sent
    "purchases": 2,  # pur_a1, pur_a3
    "payments": 8,  # 6 invoice payments + 2 purchase payments
    "refunds": 1,
    "credits": 1,
    "chargebacks": 4,  # a3 opened, a3 lost, a1 opened, a1 won
    "product_events": 6,  # 7 landed - 1 re-sent
    "product_changes": 2,
    # header-only on every fixture day: built, empty (rows: tests/test_base_experiments.py)
    "exposures": 0,
    "conversions": 0,
}


def rows(lake, sql: str) -> list[tuple]:
    with connect(lake) as con:
        return con.sql(sql).fetchall()


def test_every_base_table_has_its_hand_counted_rows(starting_history):
    for table, expected in BASE_ROWS.items():
        (count,) = rows(starting_history, f"SELECT count(*) FROM lake.base.{table}")[0]
        assert count == expected, table
    # raw keeps the re-sent line, base doesn't
    assert rows(starting_history, "SELECT count(*) FROM lake.raw.invoice_lines") == [(7,)]


def test_values_are_normalised_and_typed(starting_history):
    lake = starting_history
    # ' Pro' and 'pro ' -> pro; 'Starter' -> starter; 'usd' -> USD; "59,00" -> 59.00
    assert rows(
        lake, "SELECT plan_id, plan_tier, currency, list_price FROM lake.base.plans ORDER BY 1"
    ) == [
        ("enterprise_annual_eur", "enterprise", "EUR", Decimal("4990.00")),
        ("pro_monthly_eur", "pro", "EUR", Decimal("49.00")),
        ("pro_monthly_usd", "pro", "USD", Decimal("59.00")),
        ("starter_monthly_inr", "starter", "INR", Decimal("799.00")),
    ]
    # ' usd' -> USD, 'INR ' -> INR, empty parent / country -> NULL
    assert rows(
        lake,
        "SELECT org_id, parent_org_id, entity_country, currency FROM lake.base.organizations "
        "ORDER BY 1",
    ) == [
        ("acme_group", None, None, "EUR"),
        ("org_a", "acme_group", "DE", "EUR"),
        ("org_b", "acme_group", "US", "USD"),
        ("org_c", "acme_group", "IN", "INR"),
    ]
    # ' inr' -> INR with its own rate; rates keep six decimals
    assert rows(
        lake,
        "SELECT event_date, eur_per_unit FROM lake.base.fx_rates WHERE currency = 'INR' ORDER BY 1",
    ) == [
        (date(2026, 11, 1), Decimal("0.011000")),
        (date(2026, 11, 2), Decimal("0.010500")),
        (date(2026, 11, 3), Decimal("0.012000")),
    ]
    # "49,00" -> 49.00 and "4990,00" -> 4990.00 with ' EUR' -> EUR; 'eur' -> EUR.
    # il_a4 is re-sent: batch 1 says USD 95.00, batch 2 corrects it to 59.00 -> the latest batch wins.
    assert rows(
        lake,
        "SELECT invoice_line_id, currency, amount, discount_amount FROM lake.base.invoice_lines "
        "WHERE invoice_line_id IN ('il_a1', 'il_a2', 'il_a4', 'il_a6') ORDER BY 1",
    ) == [
        ("il_a1", "EUR", Decimal("49.00"), Decimal("9.80")),
        ("il_a2", "EUR", Decimal("49.00"), Decimal("0.00")),
        ("il_a4", "USD", Decimal("59.00"), Decimal("0.00")),
        ("il_a6", "EUR", Decimal("4990.00"), Decimal("499.00")),
    ]


def test_amounts_are_decimal_18_2_and_rates_decimal_18_6(starting_history):
    types = dict(
        rows(
            starting_history,
            "SELECT table_name || '.' || column_name, data_type FROM duckdb_columns() "
            "WHERE database_name = 'lake' AND schema_name = 'base' AND column_name IN "
            "('amount', 'fee', 'discount_amount', 'list_price', 'eur_per_unit')",
        )
    )
    assert types["invoice_lines.amount"] == "DECIMAL(18,2)"
    assert types["chargebacks.fee"] == "DECIMAL(18,2)"
    assert types["plans.list_price"] == "DECIMAL(18,2)"
    assert types["fx_rates.eur_per_unit"] == "DECIMAL(18,6)"


def test_chargebacks_keep_one_row_per_status_under_the_payment_date(starting_history):
    assert rows(
        starting_history,
        "SELECT chargeback_id, status, event_date, status_date, amount, fee "
        "FROM lake.base.chargebacks ORDER BY 1, 2",
    ) == [
        # a1's dispute: opened on 11-03 (fee 15.00), won the same day (fee 0)
        ("cb_inv_a1", "opened", date(2026, 11, 1), date(2026, 11, 3), Decimal("39.20"), Decimal("15.00")),
        ("cb_inv_a1", "won", date(2026, 11, 1), date(2026, 11, 3), Decimal("39.20"), Decimal("0.00")),
        # a3's dispute: opened on 11-02 (batch 1), 'Lost' on 11-03 (batch 2) -> lower-cased
        ("cb_inv_a3", "lost", date(2026, 11, 1), date(2026, 11, 3), Decimal("59.00"), Decimal("0.00")),
        ("cb_inv_a3", "opened", date(2026, 11, 1), date(2026, 11, 2), Decimal("59.00"), Decimal("15.00")),
    ]  # fmt: skip


def test_whole_tables_see_every_day(starting_history):
    # every account and subscription, whatever day it landed; a6 is the bank-transfer account
    assert rows(
        starting_history,
        "SELECT account_id, org_id, country_code, payment_method FROM lake.base.accounts "
        "WHERE account_id IN ('a4', 'a6') ORDER BY 1",
    ) == [("a4", "org_b", "DE", "card"), ("a6", "org_a", "DE", "bank_transfer")]
    assert rows(
        starting_history,
        "SELECT plan_id, cancelled_date FROM lake.base.subscriptions WHERE subscription_id = 'sub_a3'",
    ) == [("pro_monthly_usd", None)]


def test_subscriptions_keep_the_latest_change_then_the_latest_batch(tmp_path):
    """Independent of the fixture: a tiny landing history built through raw into base.

    sub_x: active (11-01, batch 1), cancelled (11-02, batch 1), then the old active row
      re-sent in a later batch (11-01, batch 2) -> the cancellation wins: changed_date
      is compared before the batch.
    sub_y: pro (11-01, batch 1), re-sent as starter with the same changed_date (batch 2)
      -> the latest batch wins.
    """
    header = "subscription_id,account_id,plan_id,started_date,cancelled_date,changed_date\n"
    landed = {
        ("2026-11-01", "0001"): [
            "sub_x,a1,pro_monthly_eur,2026-11-01,,2026-11-01",
            "sub_y,a2,pro_monthly_eur,2026-11-01,,2026-11-01",
        ],
        ("2026-11-02", "0001"): ["sub_x,a1,pro_monthly_eur,2026-11-01,2026-11-02,2026-11-02"],
        ("2026-11-01", "0002"): [
            "sub_x,a1,pro_monthly_eur,2026-11-01,,2026-11-01",
            "sub_y,a2,starter_monthly_inr,2026-11-01,,2026-11-01",
        ],
    }
    for (day, batch), lines in landed.items():
        folder = tmp_path / "landing" / "subscriptions" / f"event_date={day}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"batch-{batch}.csv").write_text(header + "\n".join(lines) + "\n")
    env = {**os.environ, "METRICS_DATA_DIR": str(tmp_path)}
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "packages/orchestration/raw_loader.py"),
            "load-all",
            "subscriptions",
        ],
        env=env,
        check=True,
        capture_output=True,
    )
    run("dbt", "run", "--select", "base_subscriptions", data_dir=tmp_path)
    assert rows(
        tmp_path,
        "SELECT subscription_id, plan_id, cancelled_date, changed_date "
        "FROM lake.base.subscriptions ORDER BY 1",
    ) == [
        ("sub_x", "pro_monthly_eur", date(2026, 11, 2), date(2026, 11, 2)),
        ("sub_y", "starter_monthly_inr", None, date(2026, 11, 1)),
    ]


def test_cross_table_relationships_on_daily_tables_only_warn(starting_history):
    """A day run can build before the table it points at, so these checks must not fail the run.
    Read from the manifest dbt wrote for the test lake, so a mis-written YAML (a repeated
    `config:` key silently drops the first) shows up here."""
    manifest = json.loads((dbt_target(starting_history) / "manifest.json").read_text())
    nodes = manifest["nodes"]
    checked = []
    for node in nodes.values():
        meta = node.get("test_metadata") or {}
        if node["resource_type"] != "test" or meta.get("name") != "relationships":
            continue
        model = nodes[node["attached_node"]]
        if not model["name"].startswith("base_"):
            continue
        daily = model["config"]["materialized"] == "incremental"
        if daily or (model["name"], node["column_name"]) == ("base_subscriptions", "account_id"):
            checked.append(node["name"])
            assert node["config"]["severity"].lower() == "warn", node["name"]
    # 7 daily models' account/subscription/source references: invoice_lines 2, purchases 1,
    # payments 1 + 2 source_id, refunds 1 + 2, credits 1, chargebacks 2; + subscriptions.account_id
    assert len(checked) == 13, checked

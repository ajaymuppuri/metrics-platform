"""core_metrics on changed revenue data: late rows land on their own day, and a card payment
that is both refunded and lost in a chargeback is subtracted twice (ADR-0008).

Each test builds its own lake in a temp folder (they write to it). Split from
test_core_metrics.py so pytest-xdist runs these builds beside the read-only tests. Expected
values are worked out by hand from the fixture files (tests/fixtures/revenue/, see its README),
in EUR at each event's own date: USD 0.90 / 0.92 and INR 0.011 / 0.012 on 11-01 / 11-02 / 11-03.
"""

import os
import shutil
import subprocess
import sys
from decimal import Decimal

from lakes import HISTORY_WINDOW, ROOT, connect, run, write_landing_and_load_raw
from test_core_metrics import NR, rows

D = Decimal


def nr_per_day(lake) -> dict[str, Decimal]:
    return {
        str(d): v
        for d, v in rows(
            lake,
            f"SELECT event_date, sum(amount_eur) FROM lake.core_metrics.revenue_events "
            f"WHERE {NR} GROUP BY 1 ORDER BY 1",
        )
    }


def load_raw(data_dir, table: str | None) -> None:
    subprocess.run(
        [sys.executable, str(ROOT / "packages/orchestration/raw_loader.py"), "load-all"]
        + ([table] if table else []),
        env={**os.environ, "METRICS_DATA_DIR": str(data_dir)},
        check=True,
        capture_output=True,
    )


def test_a_late_refund_and_a_late_lost_chargeback_land_on_their_own_day(tmp_path):
    """Start as if neither had arrived (raw rows removed), then let each land and rebuild
    its own day: that day's NR is correct (other days are out of scope: each dbt call
    is limited to the target day).

    Without them, per day (EUR):
      11-01: 49.00 + 49.00 + 53.10 + 53.10 + 8.79 + 4,990.00 - 9.80 - 499.00 = 4,694.19
             (a1, a2, a3, a4 USD 59.00 x 0.90, a5 INR 799 x 0.011, a6, discounts)
      11-02: purchases 20.00 + 25.00 x 0.92 = 43.00
      11-03: credit -100 x 0.012 = -1.20
    """
    write_landing_and_load_raw(tmp_path)
    with connect(tmp_path, read_only=False) as con:
        con.sql("DELETE FROM lake.raw.refunds")
        con.sql("DELETE FROM lake.raw.chargebacks WHERE lower(trim(status)) = 'lost'")
    # the two tables the test reads and everything they read (not presentation or experiments)
    run("dbt", "build", "--select", "+core_metrics_daily_revenue", *HISTORY_WINDOW,
        data_dir=tmp_path)  # fmt: skip
    assert nr_per_day(tmp_path) == {
        "2026-11-01": D("4694.19"),
        "2026-11-02": D("43.00"),
        "2026-11-03": D("-1.20"),
    }

    # The late refund (dated 11-02) arrives: 11-02 becomes 43.00 - 49.00 = -6.00, the rest stays.
    load_raw(tmp_path, "refunds")
    run("dbt", "build", "--select", "base_refunds+", "--event-time-start", "2026-11-02",
        "--event-time-end", "2026-11-03", data_dir=tmp_path)  # fmt: skip
    assert nr_per_day(tmp_path) == {
        "2026-11-01": D("4694.19"),
        "2026-11-02": D("-6.00"),
        "2026-11-03": D("-1.20"),
    }

    # The lost chargeback (status date 11-03, payment date 11-01) arrives: only 11-01 changes,
    # by -59.00 x 0.90 = -53.10: 4,694.19 - 53.10 = 4,641.09. The total is the fixture's
    # 4,641.09 - 6.00 - 1.20 = 4,633.89.
    load_raw(tmp_path, "chargebacks")
    run("dbt", "build", "--select", "base_chargebacks+", "--event-time-start", "2026-11-01",
        "--event-time-end", "2026-11-02", data_dir=tmp_path)  # fmt: skip
    got = nr_per_day(tmp_path)
    assert got == {
        "2026-11-01": D("4641.09"),
        "2026-11-02": D("-6.00"),
        "2026-11-03": D("-1.20"),
    }
    assert sum(got.values()) == D("4633.89")
    # the rollup agrees on every day
    assert rows(
        tmp_path,
        "SELECT event_date::varchar, sum(gross_billed_eur + purchases_eur - discounts_eur "
        "- credits_eur - refunds_eur - lost_chargebacks_eur) "
        "FROM lake.core_metrics.daily_revenue GROUP BY 1 ORDER BY 1",
    ) == [(d, v) for d, v in got.items()]


def test_a_card_payment_refunded_and_lost_in_a_chargeback_is_subtracted_twice(tmp_path):
    """The owner's decision (ADR-0008): no cap, the merchant really pays out twice.

    A tiny landing set on the fixture's reference data (a3: org_b, US, card): one invoice line
    USD 59.00 on 11-01, its payment, a full refund dated 11-02, and a lost chargeback of the
    payment (payment date 11-01, status date 11-03). USD 0.90 on 11-01, 0.92 on 11-02. EUR:
      11-01: invoice line + 59.00 x 0.90 = + 53.10; lost chargeback - 53.10 at the payment
             date's rate, not the status date's          -> 0.00
      11-02: refund - 59.00 x 0.92 = - 54.28             -> -54.28
    NR = 53.10 - 53.10 - 54.28 = -54.28, which is -amount at the refund day's rate: the sale
    cancels against the chargeback and the refund is the second subtraction.
    """
    landing = tmp_path / "landing"
    subprocess.run(
        [sys.executable, str(ROOT / "packages/generator/landing.py"), "fixture"],
        env={**os.environ, "METRICS_DATA_DIR": str(tmp_path)},
        check=True,
        capture_output=True,
    )
    for table in ["invoice_lines", "payments", "purchases", "credits", "refunds", "chargebacks"]:
        shutil.rmtree(landing / table)  # keep the reference tables, replace the events
    for table, header in [
        ("purchases", "purchase_id,account_id,purchase_date,product,currency,amount"),
        ("credits", "credit_id,account_id,credit_date,currency,amount,reason"),
    ]:  # no purchases or credits: header-only files, so the raw tables exist
        path = landing / table / "event_date=2026-11-01" / "batch-0001.csv"
        path.parent.mkdir(parents=True)
        path.write_text(f"{header}\n")
    for table, day, content in [
        ("invoice_lines", "2026-11-01", "il_a3,inv_a3,sub_a3,a3,2026-11-01,USD,59.00,0.00"),
        ("payments", "2026-11-01", "pay_inv_a3,a3,2026-11-01,invoice,inv_a3,card,USD,59.00"),
        ("refunds", "2026-11-02", "ref_inv_a3,a3,2026-11-02,invoice,inv_a3,USD,59.00"),
        ("chargebacks", "2026-11-01", "cb_inv_a3,pay_inv_a3,a3,2026-11-01,2026-11-03,lost,USD,59.00,0"),
    ]:  # fmt: skip
        header = {
            "invoice_lines": "invoice_line_id,invoice_id,subscription_id,account_id,invoice_date,currency,amount,discount_amount",
            "payments": "payment_id,account_id,payment_date,source_type,source_id,method,currency,amount",
            "refunds": "refund_id,account_id,refund_date,source_type,source_id,currency,amount",
            "chargebacks": "chargeback_id,payment_id,account_id,payment_date,status_date,status,currency,amount,fee",
        }[table]  # fmt: skip
        path = landing / table / f"event_date={day}" / "batch-0001.csv"
        path.parent.mkdir(parents=True)
        path.write_text(f"{header}\n{content}\n")
    load_raw(tmp_path, None)
    run("dbt", "build", "--select", "+core_metrics_revenue_events", "--event-time-start",
        "2026-11-01", "--event-time-end", "2026-11-03", data_dir=tmp_path)  # fmt: skip

    assert nr_per_day(tmp_path) == {"2026-11-01": D("0.00"), "2026-11-02": D("-54.28")}
    assert rows(
        tmp_path,
        "SELECT event_date::varchar, event_type, amount_eur FROM lake.core_metrics.revenue_events "
        f"WHERE {NR} ORDER BY 1, 2",
    ) == [
        ("2026-11-01", "chargeback_lost", D("-53.10")),
        ("2026-11-01", "invoice_line", D("53.10")),
        ("2026-11-02", "refund", D("-54.28")),
    ]

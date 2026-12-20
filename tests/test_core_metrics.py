"""core_metrics revenue tables on the hand-written revenue fixture (tests/fixtures/revenue/).

Reads the shared starting_history lake (read-only): the fixture is built through every layer
with HISTORY_WINDOW. The missing-FX test builds its own lake in a temp folder; the other tests
that change the lake are in test_core_metrics_late.py. Expected
values are worked out by hand from the fixture files (see its README), in EUR at each event's
own date: USD 0.90 / 0.92 / 0.95 and INR 0.011 / 0.0105 / 0.012 on 11-01 / 11-02 / 11-03.
"""

import csv
from decimal import Decimal

from lakes import (
    HISTORY_WINDOW,
    connect,
    run,
    write_landing_and_load_raw,
)

D = Decimal
NR = "counts_in_net_revenue"


def rows(lake, sql: str) -> list[tuple]:
    with connect(lake) as con:
        return con.sql(sql).fetchall()


def test_events_per_type_hand_counted(starting_history):
    # invoice_line 6 (a1..a6); discount 2 (a1 9.80, a6 499.00; a4's is 0.00); purchase 2;
    # refund 1; credit 1; chargeback_lost 1 (a3); chargeback_fee 2 and chargeback_opened 2
    # (a3, a1 opened); chargeback_won 1 (a1, status won on 11-03); card_payment 6 (pay_inv_a1, a3, a4, a5 on 11-01; pay_pur_a1, a3 on 11-02).
    # The sepa and bank_transfer payments are not card payments.
    assert rows(
        starting_history,
        "SELECT event_type, count(*) FROM lake.core_metrics.revenue_events GROUP BY 1 ORDER BY 1",
    ) == [
        ("card_payment", 6),
        ("chargeback_fee", 2),
        ("chargeback_lost", 1),
        ("chargeback_opened", 2),
        ("chargeback_won", 1),
        ("credit", 1),
        ("discount", 2),
        ("invoice_line", 6),
        ("purchase", 2),
        ("refund", 1),
    ]


def test_event_rows_carry_amounts_rates_and_dimensions(starting_history):
    sql = """
        SELECT event_date::varchar, org_id, country_code, plan_tier, billing_interval,
               payment_method, currency, amount, eur_per_unit, amount_eur, counts_in_net_revenue
        FROM lake.core_metrics.revenue_events WHERE event_id = '{}'"""
    # a4: org_b unit, billed in Germany (cross-border); 59.00 USD x 0.90 = 53.10
    assert rows(starting_history, sql.format("invoice_line:il_a4")) == [
        ("2026-11-01", "org_b", "DE", "pro", "monthly", "card", "USD",
         D("59.00"), D("0.900000"), D("53.10"), True)
    ]  # fmt: skip
    # a6's discount: -499.00 EUR; paid by bank transfer, enterprise annual plan
    assert rows(starting_history, sql.format("discount:il_a6")) == [
        ("2026-11-01", "org_a", "DE", "enterprise", "annual", "bank_transfer", "EUR",
         D("-499.00"), D("1.000000"), D("-499.00"), True)
    ]  # fmt: skip
    # a3's purchase on 11-02 at 0.92: 25.00 x 0.92 = 23.00
    assert rows(starting_history, sql.format("purchase:pur_a3")) == [
        ("2026-11-02", "org_b", "US", "pro", "monthly", "card", "USD",
         D("25.00"), D("0.920000"), D("23.00"), True)
    ]  # fmt: skip
    # a2's refund: payment method from the refunded invoice's payment (sepa), plan from the
    # subscription active on 11-02; -49.00 EUR
    assert rows(starting_history, sql.format("refund:ref_inv_a2")) == [
        ("2026-11-02", "org_a", "FR", "pro", "monthly", "sepa", "EUR",
         D("-49.00"), D("1.000000"), D("-49.00"), True)
    ]  # fmt: skip
    # a5's credit on 11-03: -100 INR x 0.012 = -1.20; no payment, so the account's method (card)
    assert rows(starting_history, sql.format("credit:cr_a5")) == [
        ("2026-11-03", "org_c", "IN", "starter", "monthly", "card", "INR",
         D("-100.00"), D("0.012000"), D("-1.20"), True)
    ]  # fmt: skip
    # a3's lost chargeback is filed under the payment date 11-01 at that day's rate:
    # -59.00 x 0.90 = -53.10 (not 0.95, the rate of the day it was lost)
    assert rows(starting_history, sql.format("chargeback_lost:cb_inv_a3")) == [
        ("2026-11-01", "org_b", "US", "pro", "monthly", "card", "USD",
         D("-59.00"), D("0.900000"), D("-53.10"), True)
    ]  # fmt: skip
    # the fee and the opening are not in NR: fee 15.00 USD x 0.90 = 13.50; opening amount 0
    assert rows(starting_history, sql.format("chargeback_fee:cb_inv_a3"))[0][-4:] == (
        D("-15.00"),
        D("0.900000"),
        D("-13.50"),
        False,
    )
    assert rows(starting_history, sql.format("chargeback_opened:cb_inv_a3"))[0][-4:] == (
        D("0.00"),
        D("0.900000"),
        D("0.00"),
        False,
    )


def nr_by_unit_country(lake, table_sql: str) -> dict[tuple[str, str], Decimal]:
    return {(o, c): v for o, c, v in rows(lake, table_sql)}


EXPECTED_NR = {
    # org_a DE (a1, a6): gross 49.00 + 4,990.00, purchase 20.00, discounts 9.80 + 499.00
    #   = 5,039.00 + 20.00 - 508.80 = 4,550.20
    ("org_a", "DE"): D("4550.20"),
    # org_a FR (a2): 49.00 - 49.00 refund
    ("org_a", "FR"): D("0.00"),
    # org_b DE (a4): 59.00 USD x 0.90
    ("org_b", "DE"): D("53.10"),
    # org_b US (a3): 59.00 x 0.90 + 25.00 x 0.92 - 59.00 x 0.90 (lost, on the payment date)
    #   = 53.10 + 23.00 - 53.10; the 13.50 fee is separate
    ("org_b", "US"): D("23.00"),
    # org_c IN (a5): 799 x 0.011 - 100 x 0.012 = 8.79 - 1.20
    ("org_c", "IN"): D("7.59"),
}


def test_net_revenue_by_unit_and_country_from_events(starting_history):
    got = nr_by_unit_country(
        starting_history,
        f"SELECT org_id, country_code, sum(amount_eur) FROM lake.core_metrics.revenue_events "
        f"WHERE {NR} GROUP BY 1, 2",
    )
    assert got == EXPECTED_NR
    assert sum(got[k] for k in got if k[1] == "DE") == D("4603.30")  # 4,550.20 + 53.10
    assert sum(got.values()) == D("4633.89")  # 4,550.20 + 53.10 + 23.00 + 0.00 + 7.59


def test_net_revenue_from_the_rollup_matches(starting_history):
    got = nr_by_unit_country(
        starting_history,
        "SELECT org_id, country_code, sum(gross_billed_eur + purchases_eur - discounts_eur "
        "- credits_eur - refunds_eur - lost_chargebacks_eur) "
        "FROM lake.core_metrics.daily_revenue GROUP BY 1, 2",
    )
    assert got == EXPECTED_NR


def test_fees_are_not_in_net_revenue_and_sit_on_the_payment_date(starting_history):
    # a3: 15.00 USD x 0.90 = 13.50 and a1: 15.00 EUR, both on 11-01 (their payment date)
    assert rows(
        starting_history,
        "SELECT event_date::varchar, org_id, chargeback_fees_eur FROM lake.core_metrics.daily_revenue "
        "WHERE chargeback_fees_eur > 0 ORDER BY 2",
    ) == [("2026-11-01", "org_a", D("15.00")), ("2026-11-01", "org_b", D("13.50"))]


def test_rollup_rows_for_org_b_us_on_11_01(starting_history):
    # a3 on 11-01: pro monthly, card, USD. gross 59.00 -> 53.10; lost 59.00 -> 53.10; fee 15.00 -> 13.50;
    # one invoice line, one card payment, one chargeback opened, one lost; nothing else.
    assert rows(
        starting_history,
        """SELECT parent_org_id, region, gross_billed_eur, gross_billed_local, purchases_eur,
                  discounts_eur, credits_eur, refunds_eur, lost_chargebacks_eur,
                  lost_chargebacks_local, chargeback_fees_eur, chargeback_fees_local,
                  invoice_lines, purchases, card_payments, chargebacks_opened, chargebacks_lost
           FROM lake.core_metrics.daily_revenue
           WHERE event_date = '2026-11-01' AND org_id = 'org_b' AND country_code = 'US'
             AND plan_tier = 'pro' AND billing_interval = 'monthly' AND payment_method = 'card'
             AND currency = 'USD'""",
    ) == [
        ("acme_group", "North America", D("53.10"), D("59.00"), D("0.00"), D("0.00"), D("0.00"),
         D("0.00"), D("53.10"), D("59.00"), D("13.50"), D("15.00"), 1, 0, 1, 1, 1)
    ]  # fmt: skip
    # 11-02 for the same unit: a3's purchase 25.00 USD x 0.92 = 23.00 and its card payment
    assert rows(
        starting_history,
        "SELECT purchases_eur, purchases_local, purchases, card_payments, gross_billed_eur "
        "FROM lake.core_metrics.daily_revenue WHERE event_date = '2026-11-02' AND org_id = 'org_b'",
    ) == [(D("23.00"), D("25.00"), 1, 1, D("0.00"))]


def test_a_won_chargeback_is_a_zero_row_and_a_count_on_the_payment_date(starting_history):
    # a1's dispute (EUR, org_a DE card): opened and won, both status date 11-03, filed under 11-01.
    # The won event moves no money (amount 0, not in NR) and has no fee: it is counted once.
    assert rows(
        starting_history,
        """SELECT event_date::varchar, payment_method, amount, amount_eur, counts_in_net_revenue
           FROM lake.core_metrics.revenue_events WHERE event_id = 'chargeback_won:cb_inv_a1'""",
    ) == [("2026-11-01", "card", D("0.00"), D("0.00"), False)]
    # rollup, org_a DE card EUR on 11-01: a1 is the only card payment (39.20 paid), one dispute
    # opened, one won, none lost; its fee 15.00 is the only fee
    assert rows(
        starting_history,
        """SELECT chargebacks_opened, chargebacks_won, chargebacks_lost, chargeback_fees_eur
           FROM lake.core_metrics.daily_revenue
           WHERE event_date = '2026-11-01' AND org_id = 'org_a' AND country_code = 'DE'
             AND payment_method = 'card'""",
    ) == [(1, 1, 0, D("15.00"))]
    # all won in the lake: one
    assert rows(
        starting_history, "SELECT sum(chargebacks_won) FROM lake.core_metrics.daily_revenue"
    ) == [(1,)]


def test_events_reconcile_with_base_per_day_and_currency(starting_history):
    # Signed sums straight from the base facts, per day and currency
    base = """
        SELECT d, currency, sum(a) FROM (
            SELECT event_date d, currency, amount - discount_amount a FROM lake.base.invoice_lines
            UNION ALL SELECT event_date, currency, amount FROM lake.base.purchases
            UNION ALL SELECT event_date, currency, -amount FROM lake.base.refunds
            UNION ALL SELECT event_date, currency, -amount FROM lake.base.credits
            UNION ALL SELECT event_date, currency, -amount FROM lake.base.chargebacks
                WHERE status = 'lost'
        ) GROUP BY 1, 2 ORDER BY 1, 2"""
    events = f"""
        SELECT event_date, currency, sum(amount) FROM lake.core_metrics.revenue_events
        WHERE {NR} GROUP BY 1, 2 ORDER BY 1, 2"""
    assert rows(starting_history, events) == rows(starting_history, base)
    # hand-checked: 11-01 EUR = 49 + 49 + 4,990 - 9.80 - 499 = 4,579.20; USD = 59 + 59 - 59 = 59.00
    got = {(str(d), c): v for d, c, v in rows(starting_history, events)}
    assert got[("2026-11-01", "EUR")] == D("4579.20")
    assert got[("2026-11-01", "USD")] == D("59.00")


def test_rollup_reconciles_with_events_per_day_and_currency(starting_history):
    rollup = """
        SELECT event_date, currency,
               sum(gross_billed_eur + purchases_eur - discounts_eur - credits_eur - refunds_eur
                   - lost_chargebacks_eur),
               sum(gross_billed_local + purchases_local - discounts_local - credits_local
                   - refunds_local - lost_chargebacks_local),
               sum(chargeback_fees_eur), sum(invoice_lines), sum(card_payments)
        FROM lake.core_metrics.daily_revenue GROUP BY 1, 2 ORDER BY 1, 2"""
    events = f"""
        SELECT event_date, currency,
               sum(amount_eur) FILTER (WHERE {NR}), sum(amount) FILTER (WHERE {NR}),
               -coalesce(sum(amount_eur) FILTER (WHERE event_type = 'chargeback_fee'), 0),
               count(*) FILTER (WHERE event_type = 'invoice_line'),
               count(*) FILTER (WHERE event_type = 'card_payment')
        FROM lake.core_metrics.revenue_events GROUP BY 1, 2 ORDER BY 1, 2"""
    got = rows(starting_history, rollup)
    assert got == rows(starting_history, events)
    assert len(got) == 6  # 11-01 EUR, USD, INR; 11-02 EUR, USD; 11-03 INR


def test_a_missing_fx_rate_fails_the_build(tmp_path):
    write_landing_and_load_raw(tmp_path)
    # no rates at all for 11-03: the INR credit of that day has nothing to convert with
    with connect(tmp_path, read_only=False) as con:
        con.sql("DELETE FROM lake.raw.fx_rates WHERE event_date = '2026-11-03'")
    # revenue_events and everything it reads: the failing tests are on revenue_events
    result = run("dbt", "build", "--select", "+core_metrics_revenue_events", *HISTORY_WINDOW,
                 data_dir=tmp_path, check=False)  # fmt: skip
    assert result.returncode != 0
    assert "FAIL" in result.stdout
    assert "not_null_core_metrics_revenue_events_eur_per_unit" in result.stdout
    assert "not_null_core_metrics_revenue_events_amount_eur" in result.stdout


# -- MetricFlow on core_metrics.daily_revenue (the same values, through the semantic layer) --


def mf_rows(lake, tmp_path, *args: str) -> list[dict]:
    out = tmp_path / "mf.csv"
    run("mf", "query", *args, "--csv", str(out), data_dir=lake)
    with out.open() as f:
        return list(csv.DictReader(f))


def test_metricflow_net_revenue_for_org_a_in_germany(starting_history, tmp_path):
    """NR for Org A in Germany over 2026-11-01..03: 5,039.00 + 20.00 - 508.80 = 4,550.20."""
    [row] = mf_rows(
        starting_history,
        tmp_path,
        "--metrics",
        "net_revenue",
        "--where",
        "{{ Dimension('revenue__org_id') }} = 'org_a' "
        "AND {{ Dimension('revenue__country_code') }} = 'DE'",
        "--start-time",
        "2026-11-01",
        "--end-time",
        "2026-11-03",
    )
    assert D(row["net_revenue"]) == D("4550.20")


def test_metricflow_net_revenue_by_unit_and_country(starting_history, tmp_path):
    got = {
        (r["revenue__org_id"], r["revenue__country_code"]): D(r["net_revenue"])
        for r in mf_rows(
            starting_history,
            tmp_path,
            "--metrics",
            "net_revenue",
            "--group-by",
            "revenue__org_id,revenue__country_code",
        )
    }
    assert got == EXPECTED_NR  # the same values as the events and the rollup above
    assert sum(got.values()) == D("4633.89")


def test_metricflow_components_and_chargeback_rate(starting_history, tmp_path):
    [row] = mf_rows(
        starting_history,
        tmp_path,
        "--metrics",
        "lost_chargebacks,chargeback_fees,chargeback_rate",
    )
    # One lost chargeback, a3's: 59.00 USD x 0.90 = 53.10. Fees: a3's 15.00 USD x 0.90 = 13.50
    # plus a1's 15.00 EUR = 28.50 (a1's dispute is still open, but its fee counts).
    assert D(row["lost_chargebacks"]) == D("53.10")
    assert D(row["chargeback_fees"]) == D("28.50")
    # 2 chargebacks opened / 6 card payments (both disputes are on 11-01 card payments).
    assert abs(float(row["chargeback_rate"]) - 2 / 6) < 1e-9

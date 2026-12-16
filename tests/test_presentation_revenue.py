"""presentation.daily_revenue on the revenue fixture (shared starting_history lake, read-only).

One row per day and org, NR and its components in EUR. Values are worked out by hand from
tests/fixtures/revenue/ (see tests/test_core_metrics.py for the per-country arithmetic).
"""

from decimal import Decimal

from test_core_metrics import rows

D = Decimal

# org totals over 2026-11-01..03 (the sum of the countries in test_core_metrics.EXPECTED_NR):
#   org_a = 4,550.20 (DE) + 0.00 (FR); org_b = 53.10 (DE) + 23.00 (US) = 76.10; org_c = 7.59 (IN)
#   all = 4,550.20 + 76.10 + 7.59 = 4,633.89
EXPECTED_NR_PER_ORG = {"org_a": D("4550.20"), "org_b": D("76.10"), "org_c": D("7.59")}


def test_net_revenue_per_org_is_hand_worked(starting_history):
    got = dict(
        rows(
            starting_history,
            "SELECT org_id, sum(net_revenue_eur) FROM lake.presentation.daily_revenue GROUP BY 1",
        )
    )
    assert got == EXPECTED_NR_PER_ORG
    assert sum(got.values()) == D("4633.89")


def test_one_row_per_day_and_org(starting_history):
    (n, distinct) = rows(
        starting_history,
        "SELECT count(*), count(DISTINCT (event_date, org_id)) FROM lake.presentation.daily_revenue",
    )[0]
    assert n == distinct


def test_nr_is_the_components_and_reconciles_with_core_metrics(starting_history):
    # Every row: NR = gross + purchases - discounts - credits - refunds - lost chargebacks.
    assert rows(
        starting_history,
        "SELECT count(*) FROM lake.presentation.daily_revenue WHERE net_revenue_eur != "
        "gross_billed_eur + purchases_eur - discounts_eur - credits_eur - refunds_eur"
        " - lost_chargebacks_eur",
    ) == [(0,)]
    # Per day and org, each component equals the core_metrics rollup's sum.
    cols = ["gross_billed", "purchases", "discounts", "credits", "refunds", "lost_chargebacks",
            "chargeback_fees"]  # fmt: skip
    for col in cols:
        assert rows(
            starting_history,
            f"SELECT count(*) FROM (SELECT event_date, org_id, sum({col}_eur) AS v "
            "FROM lake.core_metrics.daily_revenue GROUP BY 1, 2) c "
            "FULL JOIN lake.presentation.daily_revenue p USING (event_date, org_id) "
            f"WHERE c.v IS DISTINCT FROM p.{col}_eur",
        ) == [(0,)], col


def test_org_a_components_over_the_window(starting_history):
    # org_a: gross 49.00 (DE) + 4,990.00 (DE) + 49.00 (FR) = 5,088.00; purchases 20.00;
    # discounts 9.80 + 499.00 = 508.80; refunds 49.00 (FR); no credits or lost chargebacks.
    # NR = 5,088.00 + 20.00 - 508.80 - 49.00 = 4,550.20
    assert rows(
        starting_history,
        "SELECT sum(gross_billed_eur), sum(purchases_eur), sum(discounts_eur), sum(credits_eur), "
        "sum(refunds_eur), sum(lost_chargebacks_eur), sum(net_revenue_eur) "
        "FROM lake.presentation.daily_revenue WHERE org_id = 'org_a'",
    ) == [(D("5088.00"), D("20.00"), D("508.80"), D("0.00"), D("49.00"), D("0.00"), D("4550.20"))]

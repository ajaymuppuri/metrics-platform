# Revenue fixture

A hand-written landing folder for the revenue tables (ADR-0008): three days, 2026-11-01..03, two batches, small enough to work out every number by hand. Every golden test from epic #25 on loads it. `python packages/generator/landing.py fixture` (or the tests) copies the tree into the landing folder.

It is messy on purpose: ` Pro`, `usd`, ` EUR`, `49,00`, one invoice line sent twice. The rows below are after cleaning.

## Batches

A batch is one delivery. Batch 1 is what the source knew on 11-02; batch 2 was delivered on 11-03.

| Batch | Files |
|---|---|
| 1 | `organizations`, `countries`, `plans` (`full/`); `fx_rates` 11-01, 11-02; `accounts`, `subscriptions`, `invoice_lines`, `payments` 11-01; `purchases`, `payments` 11-02; `chargebacks` 11-01 (a3's dispute **opened**, status date 11-02); `product_events` 11-01, 11-02; `product_changes` 11-02 |
| 2 | `fx_rates` 11-03; `credits` 11-03; `refunds` 11-02 (**late**: a2's refund, delivered a day after its date); `invoice_lines` 11-01 (a4's line **re-sent** with the corrected amount: batch 1 has USD 95.00, batch 2 USD 59.00, which wins); `chargebacks` 11-01 (a3's dispute **lost**, status date 11-03; a1's dispute **opened** and **won**, both status date 11-03); `product_events` 11-02 (pe_6 **re-sent** with the page add_ons instead of dashboard, which wins) |

Chargebacks are filed under the original payment's date (`payment_date`, ADR-0008): all four rows sit in `chargebacks/event_date=2026-11-01/`, in the batch delivered on their `status_date`.

`landing.py fixture` also writes a header-only `exposures` and `conversions` file (`batch-0001.csv`) into each of the three days: they aren't in this folder, so the landing folder ends up with 21 files from here plus 2 x 3 = 6 header-only ones, 27 in all, and `raw.exposures` and `raw.conversions` exist with 0 rows.

Rows per table and day (all batches, re-sent row included): `fx_rates` 3 per day; `accounts` 6, `subscriptions` 6, `invoice_lines` 7 (6 + the re-send), `payments` 6, `chargebacks` 4 on 11-01; `purchases` 2, `payments` 2, `refunds` 1 on 11-02; `credits` 1 on 11-03; `product_events` 1 on 11-01, 6 on 11-02 (5 + the re-send); `product_changes` 2 on 11-02. Whole tables: `organizations` 4, `countries` 4, `plans` 4.

## Data

- **fx_rates** (EUR per unit): EUR 1.0 every day; USD 0.90 / 0.92 / 0.95; INR 0.011 / 0.0105 / 0.012 (11-01 / 11-02 / 11-03).
- **organizations:** acme_group (EUR); org_a (DE, EUR); org_b (US, USD); org_c (IN, INR). **countries:** DE (DACH), FR (Western Europe), US (North America), IN (APAC).
- **plans:** pro monthly EUR 49.00, pro monthly USD 59.00, starter monthly INR 799.00, enterprise annual EUR 4,990.00.
- **accounts** (created 11-01): a1 org_a DE card; a2 org_a FR sepa; a3 org_b US card; a4 org_b DE card (cross-border); a5 org_c IN card; a6 org_a DE bank_transfer. Each has one subscription `sub_<account>` from 11-01.
- **invoice lines** (11-01, one per account): a1 pro EUR 49.00, discount 9.80; a2 pro EUR 49.00; a3 pro USD 59.00; a4 pro USD 59.00; a5 starter INR 799.00; a6 enterprise annual EUR 4,990.00, discount 499.00. Each has a payment (`pay_inv_<account>`) for its amount after discount: 39.20, 49.00, 59.00, 59.00, 799.00, 4,491.00.
- **purchases** (11-02): a1 EUR 20.00; a3 USD 25.00, with payments (`pay_pur_<account>`, card).
- **refund:** a2's invoice in full, EUR 49.00, `refund_date` 11-02.
- **credit:** a5, INR 100.00, 11-03.
- **chargebacks:** a3's invoice payment (USD 59.00): opened 11-02 with fee USD 15.00, lost 11-03 (fee 0). a1's invoice payment (EUR 39.20): opened 11-03 with fee EUR 15.00, won the same day (fee 0; the fixture ends on 11-03, so the won row can't come later). Won moves no money: NR, the fee and the chargeback rate are as if it were still open; it only adds a `chargeback_won` row and `chargebacks_won` 1.
- **product events:** a1 views the dashboard on 11-01, then the add-ons page on 11-02 and clicks buy; a3 views it and clicks buy on 11-02; a4 only views it, one second before midnight. So 4 page views and 2 clicks, one click per purchase.
- **product changes** (11-02): "New price table" on the add-ons page for org_a, "Dark mode" on the dashboard for every unit.

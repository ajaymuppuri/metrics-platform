# Round 1: issue #83

**Passed, 0 must-fix.** Not an approval yet: Ajay merges this one.

All 55 descriptions and both table descriptions are true: I found none that the SQL or the data contradicts. The 6 suggestions are about wording that can be misread, and one older text that now says something else. Reviewed head: `ebb9f00`.

## Change map

| File | What it does now |
|---|---|
| `dbt/models/core_metrics/_revenue.yml` | Describes all 17 columns of `revenue_events` and 30 of `daily_revenue` (13 newly declared), and rewrites both table descriptions |
| `dbt/models/core_metrics/_experiment_visitors.yml` | Describes `visitor_id`; the other 7 columns already had a description |
| `dbt/models/core_metrics/README.md` | One sentence: every column is described, and which test checks it |
| `tests/test_dbt_ducklake.py` | One test (7 lines of code) compares declared and built columns, both ways |

No model SQL, metric, config or expected value changed, and no existing data test.

## Flow

```mermaid
flowchart LR
  B["base tables"] --> E["revenue_events<br/>signed rows"] --> D["daily_revenue<br/>positive amounts"]
  X["base.exposures,<br/>base.conversions"] --> V["experiment_visitors"]
  Y["NEW: column descriptions<br/>in the YAML"] --> M["dbt manifest"]
  M --> T{"NEW test: declared = built,<br/>none blank?"}
  E --> T
  D --> T
  V --> T
  T -- no --> F["fails, names the table"]
  T -- yes --> P["passes"]
```

## Tests

`make lint`, the README package check and `pytest`, run separately: all pass. Last line: `256 passed, 27 skipped in 85.48s`.

| Test file | Passed | Skipped |
|---|---|---|
| `test_dbt_ducklake.py` (has the new test) | 8 | 0 |
| `test_core_metrics.py`, `test_core_metrics_late.py` | 15 | 0 |
| `test_clickhouse_sink.py`, `test_clickhouse_replace_partition.py` | 0 | 27 |
| the other 21 files | 233 | 0 |

The skipped tests need a ClickHouse server. This PR doesn't touch ClickHouse.

## Acceptance criteria

| Criterion | | Evidence |
|---|---|---|
| All 55 columns have a description | ✅ | `tests/test_dbt_ducklake.py::test_the_yaml_describes_every_column_of_the_core_metrics_tables`; counted 30 + 17 + 8 |
| The test fails on a missing description and on a declared column that doesn't exist | ✅ | "Breaking the YAML" |
| `make test` passes, no other expected value changed | ✅ | "Tests"; the diff only adds to the test file |

## Findings

No must-fix. Six suggestions, with the wording I'd use:

1. **[suggestion]** `_revenue.yml:23`, `chargeback_fees_eur`: "Charged when a dispute opens" is true, but reads as if the fee counts on that day. It counts on the card payment's date.
   > Chargeback fees, in EUR, positive: one per chargeback opened, whatever its outcome, on the card payment's date. Not part of net revenue.
2. **[suggestion]** `_revenue.yml:67`, `lost_chargebacks_eur`: "it is then subtracted twice" can be read as this column being subtracted twice, or as an error to correct. The refund is a separate amount, on its own date, and can be partial.
   > Disputed amounts of lost chargebacks, in EUR, positive. If the payment was also refunded, net revenue subtracts both, as intended: the refund (in refunds_eur, on the refund date) and this amount.
3. **[suggestion]** `_revenue.yml:27, 43, 53, 63, 71, 99, 105`, the seven `*_local` columns: "in currency" doesn't read as a column name. Say "in the row's currency", as the table description does. `amount` (line 126) too: "Signed amount in the row's currency."
4. **[suggestion]** `_revenue.yml:85` and `:189`, `payment_method`: right, but the brackets make it hard to follow.
   > card, sepa or bank_transfer. How the invoice or purchase was paid; for a refund, the one refunded; for a chargeback, the disputed payment. If no payment is found, and always for a credit, the account's own method.
5. **[suggestion]** `_experiment_visitors.yml:40`, `excluded` (not changed here): `converted` can be true for an excluded visitor, so counting `converted` alone gives more than the metric.
   > True if the visitor saw more than one variant of the experiment. The experiment metrics leave these visitors out; converted can still be true for them.
6. **[suggestion]** `_daily_revenue.yml`, the `plan_tier` and `payment_method` dimensions (not changed here): they now differ from the column descriptions. The Metrics API's users see the less exact text. The build notes say so; a small follow-up could copy the new wording.

## What I ran

The numbers come from two sample lakes built from the generator with the same models (one has 1,748 events, with chargebacks), read only, and from a small lake I built in a scratch copy for the cases they lack.

### Signs and net revenue flag
```
event_type         counts  rows        min        max
card_payment       false    685       7.07  399990.00
chargeback_fee     false      4   -1200.00     -15.00
chargeback_lost    true       1     -10.00     -10.00
chargeback_opened  false      4       0.00       0.00
chargeback_won     false      1       0.00       0.00
credit             true       8   -1611.20     -12.18
discount           true     122  -66926.50      -1.07
invoice_line       true     711      10.00  399990.00
purchase           true     186      15.00    7999.00
refund             true      26 -399990.00      -2.40
```

### Rows that break a description (all 0)
```
amount_eur <> round(amount * eur_per_unit, 2)        0
EUR rows with a rate other than 1                    0
rate differs from base.fx_rates on event_date        0
duplicate event_id, or prefix <> event_type          0
event_date differs from the source's own date        0 of 1,738 (all but chargebacks)
invoice line or discount: tier or interval
  differs from the invoiced subscription's           0 of 833
other rows: tier or interval differs from the
  latest started subscription active on event_date   0 of 915 (11 had several active)
refund's method differs from the refunded payment's  0 of 26
unit or country differs from the account's           0
```

### Chargeback dates
```
status  status_date  payment     event_type         event_date      amount
opened  2026-12-01   2026-11-17  chargeback_fee     2026-11-17    -1200.00
opened  2026-12-01   2026-11-17  chargeback_opened  2026-11-17        0.00
won     2026-12-22   2026-11-17  chargeback_won     2026-11-17        0.00
opened  2026-11-30   2026-11-01  chargeback_fee     2026-11-01      -15.00
lost    2026-12-27   2026-11-01  chargeback_lost    2026-11-01      -10.00
```
Every chargeback row is on the payment's date. A chargeback has one fee, won or lost.

### daily_revenue
```
rows 771 = distinct grain 771; smallest amount, EUR and local: 0.00
net revenue: revenue_events 223533.19 = daily_revenue 223533.19
  226209.27 + 8738.98 - 5478.41 - 192.42 - 5734.23 - 10.00 = 223533.19
counts: 711 lines, 186 purchases, 685 card payments, 4 opened, 1 lost, 1 won
*_local minus the events' amounts, per currency: 0.00 everywhere
```
The other sample lake has rows on 49 of 57 days: a day without events has no row. All 5 regions, 3 units and 3 currencies appear, one name per `org_id`, and every unit has cross-border accounts.

### Fallbacks (hand-made lake, `PASS=203 WARN=0 ERROR=0`)
Account a1 (card) moves from pro monthly to enterprise annual on 11-02. Account a2 (sepa) cancels on 11-02.
```
invoice_line, old subscription, unpaid, 11-03   pro         monthly  card   account's method
discount of that line                           pro         monthly  card
purchase on 11-02, two subscriptions active     enterprise  annual   card   latest started
purchase paid by sepa, 11-03                    enterprise  annual   sepa   the payment's, not the account's
refund of that purchase                         enterprise  annual   sepa
refund of an unpaid purchase                    enterprise  annual   card   account's method
credit for a2 after it cancelled                none        none     sepa   account's method
visitor in two variants with a trial            variant NULL, excluded true, converted true
```

### Breaking the YAML
```
unchanged             passes
description removed   fails
description blank     fails
declared, not built   fails
built, not declared   fails
```

### How each description was checked

| Checked | Columns |
|---|---|
| On data and in the SQL | 14 of `revenue_events`, all 30 of `daily_revenue`, the 7 older ones of `experiment_visitors` |
| Data and the SQL agree, but the meaning comes from the decision records | `country_code` is the *billing* country (ADR-0008), in both tables; the rates are synthetic (`eur_per_unit`, ADR-0008); `visitor_id` isn't linked to accounts (ADR-0009, and no id is shared in the sample) |
| Inferred, no source says it in words | `account_id`: right as far as the SQL goes, each row takes it from its own source row and joins `base.accounts` on it |

- "Subtracted twice" is pinned by `tests/test_core_metrics_late.py::test_a_card_payment_refunded_and_lost_in_a_chargeback_is_subtracted_twice`; no sample lake has the case.
- "As known when the day was last built" follows from the daily rebuild and ADR-0008 ("applies from the next build of a day"). I read it in the SQL and didn't rebuild a day to see it.

### Docs
The AGENTS.md table asks for nothing more: no config, macro, folder, target or dependency changed. `docs/STRUCTURE.md` already describes the test file broadly enough.

## Not checked

- ClickHouse: no server here.
- An old day rebuilt after an account or plan changed (see above).
- Metrics API and MCP server weren't started. They return the two longer table descriptions as they are; their tests pass.

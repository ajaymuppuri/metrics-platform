# Issue #83: Describe every column of the core_metrics tables

## Ajay

## Round 0: implementer

- Where the sources differ, the descriptions follow the SQL. `_daily_revenue.yml` says `plan_tier` is the subscription active on the event date; for an invoice line and its discount it is the invoiced subscription. It and the README give the account's payment method only for credits; the SQL falls back to it wherever no payment is found. Both texts are left as they are.
- Inferred (no source states them in words): `account_id` (the SQL's join key) and `visitor_id` (ADR-0009's grain and "no link from visitors to accounts").
- The test reads the built lake's manifest and `DESCRIBE`s the three tables. A renamed column that has data tests fails earlier, in the fixture's `dbt build`.
- [for Ajay] ADR-0008 lists the rows of `revenue_events` without `card_payment` and `chargeback_opened`. Summing `amount_eur` over every row counts card payments twice, so the table description says to filter on `counts_in_net_revenue`.
- Memory: searched "which date a lost chargeback counts on" and "what plan_tier means in daily_revenue". Nothing helped: no hit said what either column means; the answers came from the SQL.

## Round 1: reviewer

- Passed, 0 must-fix, 6 suggestions on wording. All 55 descriptions hold in the SQL, and on sample data wherever data can show it.
- The sample data never has an unpaid invoice, a payment method other than the account's, or tier `none`, so it can't show the fallbacks. I checked them on a small hand-made lake.
- Not checked: ClickHouse, and an old day rebuilt after an account or plan changed.
- [for Ajay] `_daily_revenue.yml` still describes `plan_tier` and `payment_method` less exactly than the new column descriptions, and the Metrics API shows that text. Should a follow-up align them?
- Proposed rule (repo): when a column and a MetricFlow dimension or measure have the same name, their descriptions say the same thing; change both together.

## Round 1: implementer

- Took suggestions 1 to 5. In `excluded`, the reviewer's "The experiment metrics leave these visitors out" became "The visitor, conversion and conversion rate metrics": `experiment_excluded_visitors` counts them.
- Suggestion 6 (the `plan_tier` and `payment_method` dimensions in `_daily_revenue.yml`) is outside this issue.
- [for Ajay] Those two dimension descriptions are less exact than the column descriptions; copying the wording over would make them consistent.

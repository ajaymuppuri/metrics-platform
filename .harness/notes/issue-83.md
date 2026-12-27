# Issue #83: Describe every column of the core_metrics tables

## Ajay

## Round 0: implementer

- Where the sources differ, the descriptions follow the SQL. `_daily_revenue.yml` says `plan_tier` is the subscription active on the event date; for an invoice line and its discount it is the invoiced subscription. It and the README give the account's payment method only for credits; the SQL falls back to it wherever no payment is found. Both texts are left as they are.
- Inferred (no source states them in words): `account_id` (the SQL's join key) and `visitor_id` (ADR-0009's grain and "no link from visitors to accounts").
- The test reads the built lake's manifest and `DESCRIBE`s the three tables. A renamed column that has data tests fails earlier, in the fixture's `dbt build`.
- [for Ajay] ADR-0008 lists the rows of `revenue_events` without `card_payment` and `chargeback_opened`. Summing `amount_eur` over every row counts card payments twice, so the table description says to filter on `counts_in_net_revenue`.
- Memory: searched "which date a lost chargeback counts on" and "what plan_tier means in daily_revenue". Nothing helped: no hit said what either column means; the answers came from the SQL.

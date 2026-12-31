# ADR-0015: ARR is a level per day, at list price

Status: Accepted (2026-12-31)

## Context

Net revenue says what was billed on a day. A yearly plan is billed once, so a month with many of them looks high and the next one low. The Sales team asks a different question: what are our subscriptions worth in a year? No metric answered it. All metrics so far are flows, which add up over days. This one is a level: adding up its days means nothing.

## Decision

Owner's decision of 2026-12-31: **ARR (`annual_recurring_revenue`) on a day is every active subscription's yearly price before discounts, in EUR.** The Sales team owns it.

- **Yearly price:** the list price of the plan, x 12 if it is monthly. One-off purchases aren't recurring, so they aren't part of it.
- **Active:** from the day a subscription starts up to the day before it is cancelled. The cancellation day itself doesn't count. A plan change ends one subscription and starts another on the same day, so with that day counted twice the account would have both.
- **Rate:** the day's own, as for every other amount (ADR-0008). So ARR in EUR also moves with the exchange rate. Group by `currency` to see where that can be.
- **A period gives its last day with data,** not a sum: the measure is `non_additive` over days. By month, it is each month's last day, and for the current month the latest day.
- **A new table, `core_metrics.subscription_days`:** one row per subscription and day, from its start to the latest day. After a cancellation the rows go on with 0. Without them, a filter on a plan or unit whose subscriptions have all ended would give the last day it still had one, instead of 0.
- **A whole table, rebuilt from scratch,** not microbatch. It reads each subscription's latest state, and every build gives all days from it.

## Alternatives considered

- **After discounts.** Closer to what customers pay, but discounts are on invoice lines, one invoice at a time, and don't say what the next one gets.
- **Work it out from invoices,** for example twelve times a month's billing. Yearly plans are billed once, so most months would miss them.
- **One fixed exchange rate.** Shows growth without currency effects, but wouldn't agree with the other EUR amounts.
- **A daily rollup without single subscriptions.** Fewer rows, but nobody could check which subscriptions are in a number.
- **MRR as well.** It would be ARR / 12. Nobody asked for it yet.

## Consequences

- Past days stay right after a plan change or a cancellation: the old subscription keeps its plan and its dates. `revenue_events` differs here: it counts the cancellation day as active when it looks up an account's plan.
- **A new list price would change past days too,** because `base.plans` holds only the latest one. The generator never changes a price.
- The table grows with every subscription, ended or not: about 18,000 rows for 515 subscriptions in 61 days.
- It has no ClickHouse copy: only daily tables get one.
- An existing lake gets the table with its next build. The landing files stay as they are.

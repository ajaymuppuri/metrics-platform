# ADR-0001: Synthetic SaaS source data, EUR only, revenue on billing date

Status: Accepted (2026-12-08)

## Context
The platform must run fully offline and needs event-dated data that exercises daily partitions, backfills and late-arriving corrections. The flagship metric is daily Net Revenue ("NR revenue").

## Decision
- A seeded Python generator produces SaaS subscription data: accounts, plans, subscriptions, invoice lines (with discounts), refunds and credits.
- Defaults: 30 days of history, about 1,000 accounts, fixed seed. All configurable.
- Single currency: EUR.
- "NR" means **Net Revenue** = gross billed − discounts − credits − refunds.
- Revenue lands on the **billing (invoice) date**; refunds and credits land on their issue date. `event_date` is that date.
- A share of refunds and credits arrives late (up to 7 days after their event_date).

## Alternatives considered
- Public datasets (TPC-H/DS): not event-dated, awkward to partition.
- Ratable recognition: closer to accounting, but one invoice touches many partitions.
- Multi-currency with FX: realistic, but adds joins not needed to prove the architecture.

## Consequences
- Metrics are additive by day, which keeps partition rebuilds local.
- Late data guarantees the partition-cascade path is tested continuously.
- Adding recognized revenue or FX later means new base models and new metrics, not a redesign.

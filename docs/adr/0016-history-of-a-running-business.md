# ADR-0016: The generated history starts in July, in a business that is already running

Status: Proposed (2026-12-31)

## Context

The generated history started on 1 November 2026, so there were no two quarters to compare. And it opened with a launch day: a fifth of all customers signed up on it. From 1 July with 1,000 accounts, that day alone would bill 88,000 EUR, more than the whole of August, and any comparison of months would be about it.

## Decision

- **`lake_start_date` is 2026-07-01**, and `make lake` generates from there to today, for 1,000 accounts by default instead of 500.
- **The business opens a year earlier.** The accounts are spread over all its days, so about two thirds exist on 1 July, and their invoices and yearly renewals fall on different days.
- **Money and product use start on 1 July.** Refunds and chargebacks of earlier payments are left out: they would point at a payment that isn't in the lake.
- **Accounts and subscriptions from before 1 July are in the first day's files, with their real dates.** Dagster has no partition for an earlier day.
- **Only the default history has this.** With `DAYS=` or `--start` the business opens on the first day, as before.
- **`make lake` refuses a default history that starts on another day than the lake.** Otherwise the days before it would be built empty.

## Alternatives considered

- **Generate from July 2025 and load all of it.** No special case for the first day, but a year of days to build that nobody asked for.
- **Move the start and keep the launch day.** One line, but the launch day hides everything else in the first quarter.
- **Keep 500 accounts.** Some units and weeks would have too few purchases to compare.

## Consequences

- Every generated number changes, also those of November. A lake made before this has to be deleted and built again (`make lake-reset`, then `make lake`), which also deletes the events the exp-assignments app wrote there.
- The first two weeks of July have fewer refunds than usual, as those of earlier payments are missing. Chargebacks count on the payment's day, so none are missing.
- Building the lake takes longer, as it has about three times as many days.
- The later the history ends, the more accounts exist at first: 1,000 are spread over a longer time.

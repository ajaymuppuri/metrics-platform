# ADR-0012: Net revenue is calculated a second time from raw, on every load

Status: Accepted (2026-12-29)

## Context

Ajay asked what happens when there is a bug here that everybody missed. The tests with hand-worked numbers run on a small fixture. On the data that is really loaded, only keys, codes and missing values were checked, no amounts. A mistake that the fixture doesn't show would have gone out as a number.

## Decision

- **A data test, `net_revenue_matches_raw`, calculates net revenue again**, straight from `raw`, and compares it with `core_metrics.revenue_events` and `core_metrics.daily_revenue`.
- **It uses no model.** It follows the rules of ADR-0008, written a second time. A mistake in a `base` or `core_metrics` model isn't in it.
- **Per day, country and plan tier**, so money in the wrong place shows up even when the total is right.
- **To the cent.** The rule for rounding is the one in `dbt/models/core_metrics/README.md`, in both calculations: each movement is converted to EUR at its own day's rate and rounded to the cent, and only then added up. Both use exact decimals, so there is no tolerance. A small one would also hide a missing small credit.
- **A difference fails the build**, like the other data tests, and what is built from the table is skipped.
- **It checks the days being built.** Dagster builds single days, and another day may have new raw rows that wait for their turn.

## Alternatives considered

- **Compare `core_metrics` with `base`.** Simpler, but a mistake in `base` would be in both.
- **Compare the finished tables with each other.** `daily_revenue` is a sum of `revenue_events`, so they share every mistake but one in the rollup.
- **Only the total per day.** It wouldn't notice a wrong country or plan.
- **A script after the load.** Dagster and `make lake` would both have to call it. A data test runs in both, and is an asset check in Dagster.

## Consequences

- In Dagster, a day now waits while another raw table of the same day is loading. A late refund and a late credit load in two runs, and a day built after the first would fail the check. If the second one lands just after the day was asked for, that can still happen; the next run, for that second table, puts it right.
- After an account changes country, past days keep the old one until they are rebuilt (ADR-0008). A plain `make dbt` checks all days and then fails; `make lake` rebuilds them.
- A rule for net revenue is now in two places. Whoever changes it changes both, or the build fails.
- It can't notice wrong source data, a rule that is itself wrong, or a mistake made in both places.
- The splits by unit, interval and payment method aren't checked, nor are the other metrics, such as fees and the chargeback rate.
- Every build reads the raw money tables once more per table, under a second on the default history.

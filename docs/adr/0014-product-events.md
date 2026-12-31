# ADR-0014: Page views, clicks and releases of the product

Status: Accepted (2026-12-31)

## Context

The lake knows what customers paid, not what they did in the product before. So nobody can put purchases next to the use of the page where they are made, or next to a release. The experiment events don't help: they hold visitors, who have no account.

## Decision

- **Two daily tables from the generator:** `product_events`, a row per page view or click, and `product_changes`, a row per release. Every event belongs to an account.
- **`core_metrics.product_events` describes the account as `revenue_events` does:** unit, country, region and plan on that day, with the same names, values and rules. A metric on one can then be put next to a metric on the other, split in the same way.
- **`core_metrics.product_changes` says what was released, when, on which page and to which unit.** It doesn't say what came of it: that is for whoever reads both tables.
- **Two metrics, `product_page_views` and `product_clicks`, owned by the Product team.** They count events, not accounts. This changes ADR-0010, where that team owned nothing.
- **Two pages and one button for now:** `add_ons`, with its `buy` button, and `dashboard`. Every purchase is generated with a view and a click on the same day; some clicks have no purchase.
- **`make lake STORY=add_ons` adds releases to the generated history.** There are more stories: `STORY=all` adds every one, and several can be named with commas. It is off by default, and without it there are no releases. The details are in `packages/generator/saas.py`. `make lake` refuses it on a history made without it.

## Alternatives considered

- **Views and clicks counted per day and unit, without single events.** Smaller, but no account to link to other tables.
- **`product_changes` as a daily table.** Most days have no release, and it is read whole. So it is a plain table, like `accounts`.
- **A click carries the purchase's id.** A direct link, but a real product rarely has one, and the account and day are enough here.
- **Unique accounts as a metric too.** Nothing needs it yet.

## Consequences

- Without `STORY`, every other table's files are the same as before.
- The default history has about 145 more rows a day (about 370 since [ADR-0016](0016-history-of-a-running-business.md)), and a build has two more daily models.
- `core_metrics.product_events` gets a ClickHouse copy, like every daily `core_metrics` table. `product_changes` doesn't.
- A history made before this has no product events, so `make lake` refuses it: start over with `make lake-reset`.
- A new page or button needs a change in the generator and in the accepted values in `base`.

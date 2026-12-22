# ADR-0010: One list of teams, and a team owner on every metric

Status: Accepted (2026-12-22)

## Context
Two teams can mean different things by the same word: "revenue" is `net_revenue` to Finance and `gross_billed_revenue` to Sales. [metrics-copilot](https://github.com/ajaymuppuri/metrics-copilot) will pick the definition by the asker's team (its ADR-0015), so it needs a list of teams. This repo needs one too: each metric's `meta.owner` should be a team, but all 15 said `ajay`. Ajay asked for dummy teams for now, with both repos using the same list, and for the list to exist in the code as well as in dbt.

## Decision
- **The teams are `finance`, `growth`, `product` and `sales`.** They are dummies, until this is used at a real company.
- **dbt has the list as `groups` in `dbt/models/_teams.yml`.** dbt writes groups into `dbt/target/manifest.json`, which metrics-copilot already plans to read for its knowledge graph. It reads the teams from there and keeps no copy.
- **Python has the same list as the `Team` enum in `packages/metrics_api/teams.py`.** The Metrics API types `owner` with it, so its OpenAPI schema lists the teams. dbt YAML can't read Python, so `tests/test_teams.py` fails if the two differ.
- **`meta.owner` of every metric is one of those teams**, and a test fails if it isn't. The Metrics API and the MCP server already publish `owner`, so no field is added.

| Team | Owns |
|---|---|
| `finance` | `card_payments`, `chargeback_fees`, `chargeback_rate`, `chargebacks_opened`, `credits`, `lost_chargebacks`, `net_revenue`, `refunds` |
| `sales` | `discounts`, `gross_billed_revenue`, `purchases_revenue` |
| `growth` | `experiment_conversion_rate`, `experiment_conversions`, `experiment_excluded_visitors`, `experiment_visitors` |
| `product` | None, on purpose: metrics-copilot has to handle a team without its own definitions |

- **Models name their team too**, in `config: group:`: `finance` for `core_metrics.revenue_events`, `core_metrics.daily_revenue` and `presentation.daily_revenue`, `growth` for `core_metrics.experiment_visitors`. `raw`, `base` and the time spine have none: they serve every team.
- **The owner is the team that maintains a definition.** Which team means which metric by a word such as "revenue" is recorded in metrics-copilot's glossary, not here.
- **Two definitions are two metrics**, each with its own name and owner. No metric's formula depends on who asks.

## Alternatives considered
- **Only in dbt.** One list instead of two, but Python code would pass team names around as plain text.
- **Only in Python, or in a separate YAML file.** dbt couldn't check a model's team, and metrics-copilot, which runs in its own environment, would need another file to read or a copy to keep in step.
- **Generate one list from the other.** Safe from drift, but a build step for four names; a test does the same job.
- **dbt's `group` config on each metric instead of `meta.owner`.** dbt rejects an unknown group while parsing, so no test would be needed for that. But it doesn't reject a missing one, and `owner` is already the governance field that the API, the MCP server and the docs use.
- **The list in metrics-copilot.** Metrics are owned here, and this repo doesn't depend on that one.

## Consequences
- Adding or renaming a team changes `_teams.yml`, `teams.py` and the test here, then the pinned commit in metrics-copilot. Removing one also means giving what it owned a new owner.
- Real teams replace the dummies in the same places.
- An owner outside the list makes the API's response invalid, so the test has to catch it first.

# ADR-0010: One list of teams, and a team owner on every metric

Status: Accepted (2026-12-22)

## Context
Two teams can mean different things by the same word: "revenue" is `net_revenue` to Finance and `gross_billed_revenue` to Sales. [metrics-copilot](https://github.com/ajaymuppuri/metrics-copilot) will pick the definition by the asker's team (its ADR-0015), so it needs a list of teams. This repo needs one too: each metric's `meta.owner` should be a team, but all 15 said `ajay`. Ajay asked for dummy teams for now, with both repos using the same list, for the Python code to know the teams as well as dbt, and for the list to have one source.

## Decision
- **The teams are `finance`, `growth`, `product` and `sales`.** They are dummies, until this is used at a real company.
- **The only list is the dbt `groups` in `dbt/models/_teams.yml`.** dbt writes groups into `dbt/target/manifest.json`, which metrics-copilot already plans to read for its knowledge graph. It reads the teams from there and keeps no copy.
- **Python builds its `Team` enum from that file** when `packages/metrics_api/teams.py` is imported. The Metrics API's OpenAPI schema lists the teams from it.
- **`meta.owner` of every metric is one of those teams**, and a test fails if it isn't. The Metrics API and the MCP server already publish `owner`, so no field is added.

| Team | Owns |
|---|---|
| `finance` | `card_payments`, `chargeback_fees`, `chargeback_rate`, `chargebacks_opened`, `credits`, `lost_chargebacks`, `net_revenue`, `refunds` |
| `sales` | `discounts`, `gross_billed_revenue`, `purchases_revenue` |
| `growth` | `experiment_conversion_rate`, `experiment_conversions`, `experiment_excluded_visitors`, `experiment_visitors` |
| `product` | None at first, on purpose. Since [ADR-0014](0014-product-events.md): `product_clicks`, `product_page_views` |

- **Models name their team too**, in `config: group:`: `finance` for `core_metrics.revenue_events`, `core_metrics.daily_revenue` and `presentation.daily_revenue`, `growth` for `core_metrics.experiment_visitors`, `product` for `core_metrics.product_events` and `core_metrics.product_changes` (ADR-0014), `sales` for `core_metrics.subscription_days` (ADR-0015). `raw`, `base` and the time spine have none: they serve every team.
- **The owner is the team that maintains a definition.** Which team means which metric by a word such as "revenue" is recorded in metrics-copilot's glossary, not here.
- **Two definitions are two metrics**, each with its own name and owner. No metric's formula depends on who asks.

## Alternatives considered
- **The list written in both, with a test that they match.** Built first in this PR, then dropped: every new team meant the same edit twice. It let an editor complete `Team.FINANCE`, which nothing used.
- **The list in Python or in a separate YAML file.** dbt couldn't check a model's team, and metrics-copilot, which runs in its own environment, would need another file to read or a copy to keep in step.
- **Python reads `manifest.json` instead of the YAML.** The same list, but the file only exists after a dbt command, so importing the API could fail on a fresh checkout.
- **dbt's `group` config on each metric instead of `meta.owner`.** dbt rejects an unknown group while parsing, so no test would be needed for that. But it doesn't reject a missing one, and `owner` is already the governance field that the API, the MCP server and the docs use.
- **The list in metrics-copilot.** Metrics are owned here, and this repo doesn't depend on that one.

## Consequences
- Adding a team is one edit, in `_teams.yml`. metrics-copilot gets it when its pinned commit moves. Renaming or removing one also means giving what it owned a new owner.
- Real teams replace the dummies in that file, plus the owners.
- The API needs `dbt/models/_teams.yml` when it starts. Its docs list a new team after a restart.
- The API passes on the owner in dbt's artifacts without checking it. It re-reads those while it runs, so an owner can be newer than its list of teams, and refusing it would break `GET /metrics` for every metric. `tests/test_teams.py` does the checking.

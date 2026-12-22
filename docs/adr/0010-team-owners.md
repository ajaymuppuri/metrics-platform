# ADR-0010: One list of teams, and a team owner on every metric

Status: Accepted (2026-12-22). Not built yet: #75.

## Context
Two teams can mean different things by the same word: "revenue" is `net_revenue` to Finance and `gross_billed_revenue` to Sales. [metrics-copilot](https://github.com/ajaymuppuri/metrics-copilot) will pick the definition by the asker's team (its ADR-0015), so it needs a list of teams. This repo needs one too: each metric's `meta.owner` should be a team, but all 15 say `ajay` today. Ajay asked for dummy teams for now, with both repos using the same list.

## Decision
- **The teams are `finance`, `growth`, `product` and `sales`.** They are dummies, until this is used at a real company.
- **The list is declared once, as dbt `groups` in `dbt/models/_teams.yml`.** dbt writes groups into `dbt/target/manifest.json`, which metrics-copilot already plans to read for its knowledge graph. It reads the teams from there and keeps no copy.
- **`meta.owner` of every metric is one of those teams**, and a test fails if it isn't. The Metrics API and the MCP server already publish `owner`, so their shape doesn't change.

| Team | Owns |
|---|---|
| `finance` | `card_payments`, `chargeback_fees`, `chargeback_rate`, `chargebacks_opened`, `credits`, `lost_chargebacks`, `net_revenue`, `refunds` |
| `sales` | `discounts`, `gross_billed_revenue`, `purchases_revenue` |
| `growth` | `experiment_conversion_rate`, `experiment_conversions`, `experiment_excluded_visitors`, `experiment_visitors` |
| `product` | None, on purpose: metrics-copilot has to handle a team without its own definitions |

- **The owner is the team that maintains a definition.** Which team means which metric by a word such as "revenue" is recorded in metrics-copilot's glossary, not here.
- **Two definitions are two metrics**, each with its own name and owner. No metric's formula depends on who asks.

Checked on 2026-12-22 with dbt 1.12.8 on a scratch copy: all four groups parse and appear in the manifest, including one that owns nothing.

## Alternatives considered
- **A Python enum or a separate YAML file.** Easy to import here, but metrics-copilot runs in its own environment and doesn't import this repo's code, so it would need another file to read or a copy to keep in step.
- **dbt's `group` config on each metric instead of `meta.owner`.** dbt rejects an unknown group while parsing, so no test would be needed for that. But it doesn't reject a missing one, and `owner` is already the governance field that the API, the MCP server and the docs use.
- **The list in metrics-copilot.** Metrics are owned here, and this repo doesn't depend on that one.

## Consequences
- Adding or renaming a team is a change to `_teams.yml` here, then a new pinned commit in metrics-copilot. Removing one also means giving its metrics a new owner.
- Real teams replace the dummies in one file, plus the metrics' owners.
- `scripts/sort_dbt_yaml.py` has to know the `groups` section.

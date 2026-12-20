# Claude setup

The MCP server (`packages/mcp_server/server.py`) lets Claude answer metric questions from the certified MetricFlow definitions. It runs on your laptop over stdio: Claude starts it when a conversation needs it and stops it afterwards. Only Claude's reasoning is remote; definitions, SQL and data stay local.

## Before you register it

```bash
make install    # the server runs with .venv/bin/python
make lake       # builds the lake and dbt/target/ (definitions and lineage)
```

The server reads `dbt/target/semantic_manifest.json` and `manifest.json`, and re-reads them when dbt rewrites them, so changes to metric YAML show up after `make dbt` without restarting anything. It opens the lake read-only, so Dagster can keep running.

## Claude Code

```bash
make mcp-register
```

This runs `claude mcp add --scope local metrics-platform -- <repo>/.venv/bin/python <repo>/packages/mcp_server/server.py`: available in this repo, for you only. Check it with `claude mcp list`; remove it with `claude mcp remove metrics-platform`.

## Claude desktop app

```bash
make mcp-config
```

prints an entry with absolute paths. Add it under `mcpServers` in `~/Library/Application Support/Claude/claude_desktop_config.json` (Settings → Developer → Edit Config), then quit and reopen the app. The server shows up as **metrics-platform**.

## Tools

| Tool | What it does |
|---|---|
| `list_metrics(search?)` | Lists metrics, or finds them by name, label, synonym or description |
| `describe_metric(name)` | Definition, governance fields (owner, certified, synonyms, currency, …), dimensions, the SQL by day, lineage down to `raw` |
| `compile_metric_query(...)` | The MetricFlow SQL for a query, not run |
| `run_metric_query(...)` | Runs it read-only: rows, whether they were truncated, and the SQL |
| `get_experiment_results(experiment, start?, end?)` | A/B test results, the same JSON as `GET /experiments/{key}/results`: each variant's visitors, conversions and rate, and each non-control variant against `control` (lifts, 95% interval, p-value), all as unrounded fractions ([ADR-0009](adr/0009-experiment-results.md)) |

Query arguments: `metrics`, `group_by` (e.g. `metric_time__day`, `__week`, `__month`, or a dimension from `describe_metric`), `where` (MetricFlow filters such as `{{ Dimension('revenue__country_code') }} = 'DE'`), `order_by` (`-` prefix for descending), `start` / `end` (inclusive `YYYY-MM-DD`), `limit`. Rows are capped at 1,000 and queries at 30 s (`METRICS_MAX_ROWS`, `METRICS_QUERY_TIMEOUT` in the server's environment).

There's no free-form SQL tool (ADR-0006).

## Try it

- "Which metrics do we have?"
- "What was daily net revenue in the first week of November?" (on the test fixture 2026-11-01..03, the group's total is 4,633.89)
- "Show net revenue by plan tier on 2026-11-03, and the SQL you used."
- "What was NR for Org A in Germany in November?" — Claude should use `net_revenue` filtered on `revenue__org_id` = `org_a` and `revenue__country_code` = `DE`, and show the SQL (4,550.20 on the test fixture 2026-11-01..03).
- "What's the chargeback rate?"
- "Is try_it_free beating control in pricing_button_text?" — Claude should call `get_experiment_results` and give the lift in points and the p-value (on the experiment test fixture: 60% vs 75%, +15 points, p = 0.64, not significant).
- "What's our churn rate?" — no metric covers it, so Claude should say so rather than guess.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `dbt_artifacts_missing` | `make dbt ARGS=parse` (or `make lake`) |
| `lake_missing` | `make lake` |
| Server fails to start in the desktop app | Run `make mcp` in a terminal: it should wait silently for input (Ctrl-C to quit). Any error printed there is the cause. Check the paths from `make mcp-config` still exist. |
| Answers are about an old definition | dbt hasn't rebuilt `dbt/target/` since the YAML changed: `make dbt ARGS=parse` |

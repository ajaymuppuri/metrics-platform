# ADR-0004: MetricFlow on the core metrics layer as the metrics source of truth

Status: Accepted (2026-12-08)

## Context
Metric definitions must be the single source of truth, published by an API and used by an AI layer that suggests and runs SQL.

## Decision
- Define semantic models and metrics in dbt YAML with **MetricFlow** (Apache-2.0 since 0.209).
- Semantic models sit on the **core metrics layer** (`core_metrics.daily_revenue`, grain event_date × plan_tier × billing_interval × country).
- Governance fields (owner, certified, synonyms, currency, revenue timing) live in each metric's `meta`.
- A thin FastAPI service publishes `semantic_manifest.json` plus lineage from `manifest.json` and compiles requests through MetricFlow's Python engine.

## Alternatives considered
- Custom YAML spec + own compiler: full control, but we would own validation and join-aware SQL generation.
- Cube: a separate Node service that duplicates the API we want to build.
- Semantic models on base tables: maximally sliceable, slower; rejected in favour of a governed rollup.

## Consequences
- SQL is deterministic and governed; the AI layer never hand-writes SQL.
- Only rollup dimensions are sliceable; new dimensions require changing `core_metrics.daily_revenue`.
- The dbt open-source stack has no Semantic Layer HTTP API (that is dbt platform only), so we build our own.

## Update (2026-12-15, ADR-0008)
Semantic models stay on the rollup, `core_metrics.daily_revenue` (now by parent org, business unit, country, region, plan tier, billing interval, payment method and currency). `core_metrics.revenue_events` is the event-level table for analysis (and ClickHouse), not a semantic model. See [ADR-0008](0008-revenue-data-model.md).

# ADR-0006: AI layer as an MCP server for Claude; governed SQL only

Status: Accepted (2026-12-08)

## Context
The AI layer must answer questions like "what is my daily NR revenue?" by looking up definitions, explaining the underlying tables and producing SQL that runs on the lake. This is the one place remote calls are acceptable.

## Decision
- Ship a local **MCP server** (official MCP Python SDK, stdio) that wraps the Metrics API, used from the Claude desktop app or Claude Code.
- Tools: `list_metrics`, `describe_metric`, `compile_metric_query`, `run_metric_query`.
- Claude maps the question to a structured metric request; MetricFlow generates the SQL; execution is read-only with a row limit.
- No free-form SQL tool.

## Update (PR 7)
The MCP server calls the Metrics API's service module in-process instead of the API over HTTP. It shares every rule (MetricFlow-only SQL, read-only lake, limits) and removes the need for the API to be running when Claude starts the server.

## Alternatives considered
- A bundled local LLM (Ollama etc.): more moving parts and weaker reasoning on a laptop.
- Letting the LLM write SQL from definitions: flexible, but ungoverned and harder to trust.
- Adding an ad-hoc read-only SQL tool: useful for exploration, deferred.

## Consequences
- Answers are always grounded in certified definitions.
- Questions that no metric covers return a structured "no matching metric" so Claude can say so rather than guess.

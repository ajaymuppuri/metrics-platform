# Roadmap

Implementation is split into PRs, each independently reviewable and green in CI. Trigger them in order; each lists its scope and acceptance criteria. See [DESIGN.md](DESIGN.md) for the architecture.

Dagster arrived early (PR 3, now part of epic #25) so the refresh loop can be watched from then on: drop synthetic files with `make drop`, and watch Dagster rebuild only the affected dates.

---

## PR 1 — Scaffold and compatibility check ✅

**Done**
- Pinned stack in `uv.lock`; Makefile (`install`, `run`, `test`, `dbt`, `mf`, `lake-reset`, `reset`); CI workflow.
- `dbt/` dbt project with DuckLake (SQLite catalog) attached in `profiles.yml`.
- A first model, semantic model and metric (replaced by the revenue data in #36); `tests/test_dbt_ducklake.py` proves partitioned writes, single-day rebuilds (dbt microbatch), MetricFlow queries and concurrent reads.
- Finding: the SQLite catalog allows one writer at a time, so dbt uses one thread and Dagster must serialize lake writes (DESIGN.md §5).

## Revenue data (epic #25)

Replaces PRs 2, 3 and 4 of the original plan. The data model is in [ADR-0008](adr/0008-revenue-data-model.md). Each sub-issue is one PR that leaves `main` working, in this order:

1. #26 Decision record and docs (ADR-0008; docs only) ✅
2. #27 Generator: reference data (organizations, countries, plans), FX rates, accounts, subscriptions; `make generate`, `make drop`, `make undrop` for them; 500 accounts, seed 42 (history from `lake_start_date` since #35). ✅
3. #28 Generator: invoice lines, purchases, payments, refunds, credits (late refunds up to 14 days, credits up to 7). ✅
4. #29 Generator: chargebacks with a dispute lifecycle (opened, then won or lost; fee). ✅
5. #30 Raw loading and the landing sensor for every table, including whole tables (`full/`); one run per table and range of consecutive changed days; the hand-written revenue fixture (`tests/fixtures/revenue/`). ✅ The automation condition for plain base dimension tables (a plain base dimension table rebuilds when any day of its raw source changes, and the affected `core_metrics` days run after it in the same evaluation, ADR-0008) needs the base models, so it moves to #31.
6. #31 `base` models for every source, with tests, and the automation condition for plain base dimension tables (from #30): whole tables rebuild when any day of their raw source changes; daily tables ignore whole-table updates (a new account doesn't rebuild every day) but wait for a pending whole-table rebuild.
7. #32 `core_metrics`: FX conversion, `revenue_events`, `daily_revenue`, time spine; reconciliation test; ClickHouse DDL for both tables (`clickhouse/core_metrics/revenue_events.sql`, `daily_revenue.sql`), so their copies work as soon as they exist. ✅ (`revenue_events` has the nine event types; late refunds and late lost chargebacks rebuild only their own day.)
8. #33 MetricFlow metrics (gross billed, purchases, discounts, credits, refunds, lost chargebacks, chargeback fees, `net_revenue`, `chargeback_rate`), `presentation`, API and MCP on the new data; golden queries. ✅
9. #34 Example analyses on the ClickHouse copies of both `core_metrics` tables (`docs/clickhouse-analysis.md`; the DDL files and their copy test arrived with #32; a test runs every query). ✅
10. #35 `make run` rebuilds from scratch (`FRESH=0` keeps the data). **Decided (2026-12-16):** the lake keeps `lake_start_date` 2026-11-01 (2026-07-01 since [ADR-0016](adr/0016-history-of-a-running-business.md)) and the generator's default history starts there (about 45 days to today; `DAYS=` overrides), so base tables keep every generated day and no late refund points at an invoice from before the lake starts. `make lake` generates the history instead of copying a fixed one. The landing sensor's first tick on a fresh instance loads only days raw doesn't hold. Follow-up #51 (done): the generator writes a header-only batch for every daily table on each day without rows, so a dropped day always reaches `core_metrics`.
11. #36 Retire PR 1's placeholder data (its tables, metric, example files and ClickHouse table), move its tests onto the revenue fixture and remove it from the docs. ✅

**Status:** the epic is done. The #52 follow-up is done: `ACCOUNTS=N` gives exactly N accounts (day 1 at least 1), and a build passes when a daily table has no rows (tests for both).

**Acceptance (epic)**
- After `make run`, a fresh 500-account dataset (from 2026-11-01 to today) is generated, built through every layer and present in ClickHouse.
- NR for Org A in Germany for a month is the same in ClickHouse SQL, `POST /query/run` and Claude's `run_metric_query`; a golden test pins it on the fixture.
- `make drop` adds a day plus late refunds, credits and chargeback updates for earlier days, and only those days are rebuilt, in the lake and in ClickHouse.

**Kept from the original PR 3** (done in PR 3's first version, on PR 1's placeholder data): dbt models as Dagster assets keyed `layer/table`, daily partitions with single-run backfills, dbt tests as asset checks, the `lake_writer` pool limited to 1, telemetry off.

---

## Experiment results (epic #61)

Imports the exposures and trial starts that the [exp-assignments](https://github.com/ajaymuppuri/exp-assignments) app writes (its epic #6) and answers "is `try_it_free` beating `control`?" with the same numbers in MetricFlow, the Metrics API and Claude. The decisions are in [ADR-0009](adr/0009-experiment-results.md). Each sub-issue is one PR, in this order:

1. #62 Decision record and docs (ADR-0009; docs only) ✅
2. #63 Landing and raw: `exposures` and `conversions` in `RAW_TABLES` and the raw sources; the generator owns only its revenue tables (batch numbering, `undrop`, status, "is landing empty" checks); `generate` and `fixture` write header-only experiment files into generated days without one. ✅
3. #64 `base_exposures` and `base_conversions` (microbatch, deduplicated on `event_id`, `event_time` as a UTC timestamp) and the experiments fixture (`tests/fixtures/experiments/`). Needs #63. ✅
4. #65 `core_metrics.experiment_visitors` (whole table: first exposure, exclusion, 168-hour attribution) and four metrics: `experiment_visitors`, `experiment_conversions`, `experiment_conversion_rate`, `experiment_excluded_visitors`. Needs #64. ✅
5. #66 `GET /experiments`, `GET /experiments/{key}/results` (two-proportion z-test, unrounded fractions) and the MCP tool `get_experiment_results`. Needs #65. ✅

**Acceptance (epic)**
- `make run` here; then exp-assignments' service and app with `EVENTS_DIR` set to the absolute path of this repo's `data/landing`; then `make simulate VISITORS=1000`. After the next Dagster refresh, `/experiments/pricing_button_text/results` shows control 517 visitors and 47 trials, `try_it_free` 483 and 57 (+2.71 points, p = 0.16). Running `simulate` again with the same seed adds no new visitors.
- Claude's `get_experiment_results` returns the same numbers.
- A fresh `make run` with the app stopped still builds, with empty experiment tables.

**Out of scope:** sequential testing, sample-ratio checks, more than one conversion event, revenue per visitor, linking visitors to accounts, a presentation table, ClickHouse copies, filtering out visitors whose window is still open, and changes to exp-assignments.

---

## Sample experiment (issue #77) ✅

`make lake EXPERIMENTS=sample` adds the hand-worked experiment of `tests/fixtures/experiments/` to `exposures` and `conversions`, so experiment results can be tried where the exp-assignments app has never run. Off by default, `make run` included; refuses when the app has written there ([ADR-0009](adr/0009-experiment-results.md) §2).

**Out of scope:** a generated experiment with thousands of visitors.

---

## Team owners (issue #75) ✅

Every metric has a team as its owner, and so has every `core_metrics` and `presentation` table except the time spine. The dummy teams are dbt `groups` in `dbt/models/_teams.yml`, the only list; Python builds its `Team` enum from that file. metrics-copilot's Phase 1 reads them from dbt's manifest, to answer with the asker's team's definition. Who owns what is in [ADR-0010](adr/0010-team-owners.md).

**Out of scope:** real teams or people, access rules, and new metrics.

---

## PR 5 — Dagster orchestration

Folded into the revenue data epic (#25).

## PR 6 — Metrics API ✅

**Done**
- `packages/metrics_api/`: `service.py` (MetricFlow adapter) and `app.py` (FastAPI) with every endpoint below; `make api`.
- Execution on its own DuckDB connection: lake attached read-only, one SELECT only, file access limited to `data/`, row cap and timeout. Structured errors.
- `tests/test_metrics_api.py` on the revenue fixture lake; governance `meta` (owner, synonyms, …) on every metric.
- `make run` starts the API with ClickHouse and Dagster.
- Golden query for `net_revenue` (NR for Org A in DE = 4,550.20) since #33 of epic #25.

**Scope**
- FastAPI: `/health`, `/metrics`, `/metrics/{name}` (with lineage), `/dimensions`, `/query/compile`, `/query/run`.
- MetricFlow engine adapter module; read-only DuckLake attachment; row limit and timeout; structured errors.

**Acceptance**
- Contract tests for every endpoint on a tiny seeded lake.
- `/query/run` for `net_revenue` by day matches the golden query (on the new data from #33).

## PR 7 — MCP server and Claude setup ✅

**Done**
- `packages/mcp_server/server.py` (MCP Python SDK 2, stdio) with the four tools; it calls `metrics_api/service.py` in-process, so Claude needs no running API (DESIGN.md §9).
- `make mcp`, `make mcp-register` (Claude Code), `make mcp-config` (desktop app); `docs/claude-setup.md`.
- `tests/test_mcp_server.py`: tools through the SDK client, in-process and over stdio. Synonym lookup is tested with `NR` → `net_revenue`.

**Scope**
- MCP server (stdio): `list_metrics` (name + synonym search), `describe_metric`, `compile_metric_query`, `run_metric_query`.
- `docs/claude-setup.md` for the Claude desktop app and Claude Code; `make mcp`.

**Acceptance**
- Tool tests with the MCP SDK test client.
- "NR" resolves to `net_revenue`; unknown metrics return a structured "no matching metric".

## PR 8 — End-to-end CI and demo

**Scope**
- CI runs the full pipeline on a tiny dataset (the hand-written fixture of epic #25): ruff, generator, dbt build, MetricFlow validation, golden queries, pytest.
- `make demo`: backfill, then answer "what is my daily NR revenue?" through the API (`make run` rebuilds from scratch since #35).
- README with quick start and architecture diagram.

**Acceptance**
- A fresh clone reaches a working demo with `make install && make demo`.

## PR 9 — ClickHouse analysis sink (optional)

Copies the `core_metrics` tables into a local ClickHouse. See DESIGN.md §7a and ADR-0007. Split in two: 9a proves the ClickHouse mechanics in CI, 9b builds the sink; every daily `core_metrics` table gets its copy automatically once its DDL file exists (`revenue_events` and `daily_revenue` since #32).

### PR 9a — ClickHouse in CI and a check of the copy mechanics (issue #21) ✅

**Done**
- CI runs the ClickHouse tests against `clickhouse/clickhouse-server:26.8.46.6`; they are required there and skip locally without a server.
- Findings (DESIGN.md §7a): the Arrow round-trip is exact; `REPLACE PARTITION` swaps one day idempotently; it **refuses** a stage without that day, so an empty day is handled with `DROP PARTITION`, which is safe even when the day has no data.

**Scope**
- CI: a `clickhouse/clickhouse-server` service container (pinned), with `CLICKHOUSE_*` settings passed to `make test`.
- `tests/conftest.py`: a ClickHouse client fixture (skips locally without a server, fails in CI) and a throwaway database per test.
- A test file (`tests/test_clickhouse_replace_partition.py`): Arrow from DuckDB round-trips exactly; `REPLACE PARTITION` from a staging table swaps exactly one day, twice without duplicates; what `DROP PARTITION` and `REPLACE PARTITION` do on a day with no rows.

**Acceptance**
- CI green, with the ClickHouse tests run (not skipped); locally without ClickHouse they skip.
- Findings recorded in DESIGN.md §7a.

### PR 9b — ClickHouse sink (issue #22) ✅

**Done**
- `packages/orchestration/clickhouse_sink.py`: `copy_day` (lake day → Arrow → stage → `REPLACE PARTITION`, or `DROP PARTITION` for an empty day), `check_day`, and `load-all` for `make ch-load`.
- DDL per table in `packages/orchestration/clickhouse/core_metrics/`; `revenue_events.sql` and `daily_revenue.sql` since #32.
- Dagster: `clickhouse/core_metrics/<table>` for every daily `core_metrics` table (from the dbt manifest), daily partitions, `eager_any_day`, pool `clickhouse_writer`, check `matches_lake`. Loaded only with `CLICKHOUSE_ENABLED=1`, which `make run` / `make dagster` set from `CLICKHOUSE`.
- Tests: copy and check against ClickHouse in CI (`tests/test_clickhouse_sink.py`), the asset graph and DDL coverage (`tests/test_orchestration.py`), automation (`tests/test_auto_refresh.py`).

**Acceptance**
- With `make run` up and the full history landed, `make ch-load` fills `core_metrics.revenue_events` and `core_metrics.daily_revenue` in ClickHouse, and every check passes.
- A day changed by `make drop` / `make undrop` is re-copied in ClickHouse by itself, and only that day.
- With `CLICKHOUSE=0`, Dagster loads and runs without ClickHouse installed.
- CI green, with the ClickHouse tests run.

# PR #76, round 1 review

Reviewed head: 09973f3351c3fb8735a081957a36a28f58cd7be6 (branch claude/project-thread-j2sg4z).

Issue #75 (team owners), decision in ADR-0010. Three commits on top of `origin/main` (`e0fe005`).

## 1. Verdict

**CHANGES NEEDED**, one must-fix item. The list of teams has one source, the 15 metric owners and 4 model groups match the issue, no number or formula changes, and `make test` passes. The problem is the strict `Team` type on the API's response: when dbt's artifacts name an owner that the running process doesn't know, `GET /metrics` and that metric's page answer 500. That happens after an ordinary `git pull` followed by `make api`, and when a new team takes over a metric while the API runs. README and DESIGN both say the second case works without a restart.

## 2. Change map

| File | What it does now |
|---|---|
| `dbt/models/_teams.yml` (new) | dbt `groups` `finance`, `growth`, `product`, `sales`, each with a "Dummy team" description and an owner name. No people or addresses. |
| `packages/metrics_api/teams.py` (new) | `load_teams` reads the group names with PyYAML; `Team` is a `StrEnum` built at import. The path is relative to the file, not to the working directory. |
| `packages/metrics_api/app.py` | `MetricSummary.owner` (and so `MetricDetail.owner`) is `Team \| None`; example `finance`. |
| `_daily_revenue.yml`, `_experiment_visitors.yml` | `meta.owner` of the 15 metrics. |
| `_revenue.yml`, `_experiment_visitors.yml`, `_presentation_revenue.yml` | `config: group:` on four models. |
| `scripts/sort_dbt_yaml.py` | `groups` after `version` in the section order and the docstring. |
| `tests/test_teams.py` (new), `test_mcp_server.py`, `test_metrics_api.py`, `test_sort_dbt_yaml.py` | Owners of every metric and model, the loader, the enum against the manifest, the MCP tool's owner, the sort. |
| ADR-0010 (new), AGENTS, DESIGN, ROADMAP, STRUCTURE, three dbt READMEs | The rule and where the list lives. |

## 3. Acceptance criteria and the issue's tests

| Criterion | Evidence | Met |
|---|---|---|
| The teams are listed once, in dbt, and Python reads them from there | I added a fifth team to `_teams.yml` only: a new process had `Team.SUPPORT`, and lint and `tests/test_teams.py` passed. No second list in code. | yes |
| No metric has an owner outside the list, and a test fails if one does | `refunds` with owner `ajay`, and `refunds` with no owner: `test_every_metric_is_owned_by_a_team` fails both times. | yes |
| `make test` passes | 244 passed, 27 skipped. | yes |
| Owners: finance 8, sales 3, growth 4, product 0 | Same on the running API, metric by metric. | yes |
| Models: finance for three, growth for one, none on `raw`, `base` and the time spine | YAML and `MODEL_OWNERS`. An unknown group on a model is refused by dbt: `Invalid group 'marketing', expected one of [...]`. | yes |
| Enum equals the manifest's groups; the loader is tested on a small file and fails without groups | `tests/test_teams.py` | yes |
| `describe_metric` returns owner `sales` | `test_describe_metric_names_the_owning_team` | yes |
| `GET /metrics/gross_billed_revenue` returns owner `sales` | It does when run (§4), but no test asserts it. See suggestion 1. | behaviour yes, test no |
| `sort_dbt_yaml.py --check` fails on unsorted groups | I unsorted `_teams.yml`: `Not sorted`, exit 1. The new test covers the sort itself. | yes |

Expected owners in the tests are hard-coded. Other consumers I checked:

- **Dagster:** dagster-dbt's default would name asset groups after dbt groups. `LayerTranslator.get_group_name` returns the schema first, so the assets stay grouped by layer; I loaded the asset graph and confirmed it. No asset gets an owner, because the teams have no email.
- **MCP server:** it reads `meta` directly and doesn't use `Team`, so the must-fix item doesn't affect it.
- **Other working directories:** importing `metrics_api.app` from `/tmp` works.
- **ADR-0010's claim that dbt rejects an unknown group on a metric:** true with dbt 1.12.8.
- **Leftover `ajay`:** none in code or YAML. ADR-0009 line 75 still says owner `ajay`; it's an accepted record of its time.

## 4. What I ran

- `make lint`: passed.
- `.venv/bin/python -m pytest -n0 -q tests/test_teams.py tests/test_sort_dbt_yaml.py`: 16 passed.
- `make test`: `244 passed, 27 skipped in 202.81s`, exit 0. The 27 are the ClickHouse tests: no server here, so they didn't run. The CI `test` check on this head is green.
- `make generate ACCOUNTS=50`, then `make lake`: `PASS=203 WARN=0 ERROR=0`.
- `make api API_PORT=8101`:
  - `/health`: `ok`, 15 metrics.
  - `/metrics`: 15 metrics; finance 8, growth 4, sales 3.
  - `/metrics/gross_billed_revenue`: owner `sales`.
  - `/openapi.json`: `Team` enum `finance, growth, product, sales`.
  - `POST /query/run`, `net_revenue` and `gross_billed_revenue` by day, 2026-11-02 to 11-04: 8.78 / 8.78 and 41.29 / 49.00. `presentation.daily_revenue` gives the same with `make sql`. No row for 11-04 in either.
- The experiments in §3 and §5. I restored every file after each one and stopped the API processes I started.

## 5. Must-fix

1. **`GET /metrics` answers 500 when dbt's artifacts name an owner this process doesn't know** (`packages/metrics_api/app.py:107`, with `packages/metrics_api/teams.py:25`). `Team` is fixed at import, but the service re-reads the manifest whenever dbt rewrites it, and `make api` parses only if the manifest is missing. Two ordinary cases reach it, and I reproduced both:

   - **After pulling this PR into a checkout that already has a `dbt/target`.** I put a manifest parsed from `origin/main`'s dbt project in `dbt/target` and ran `make api`:

     ```
     /health                 200 {"status":"ok","metrics":15,...,"problems":[]}
     /metrics                500 Internal Server Error
     /metrics/net_revenue    500 Internal Server Error
     /metrics?search=NR      500 Internal Server Error
     /dimensions             200
     ```

     The log says `Input should be 'finance', 'growth', 'product' or 'sales' [... input_value='ajay']`. `owner` was a plain string before, so the same artifacts passed. It lasts until something parses dbt again. A default `make run` rebuilds first, so it isn't affected.

   - **A new team takes over a metric while the API runs.** I added `support` to `_teams.yml`, gave it `refunds`, and ran `make dbt ARGS=parse`. `/metrics` and `/metrics/refunds` answered 500 until a restart; the other metrics' pages were fine.

   One unknown owner takes down the whole list, `/health` still says `ok`, and the body is plain text although `app.py` promises JSON errors. The docs are now wrong too: README line 132 says the API "picks up dbt's new definitions without a restart", and DESIGN.md line 292 says "`make dbt` updates the API without a restart". ADR-0010's consequences mention a restart "to see a new team" and say the test catches a bad owner first; the test can't catch either case, because the YAML is valid in both.

   Any fix that keeps the API answering is fine. For example, keep the enum in the OpenAPI schema but let an unknown owner through in responses, or return a structured error that says what to run, plus a parse in `make api` and `start_api` when the manifest is older than the YAML. Please add a test with an owner outside the list, and make README, DESIGN and the ADR match the behaviour.

## 6. Suggestions (non-blocking)

1. **The issue's API test is missing** (`tests/test_metrics_api.py`). The issue asks for `GET /metrics/gross_billed_revenue` to return `sales`. Only the MCP half is tested, and `GET /metrics` for `net_revenue`. One assertion covers it.
2. **A paragraph ended up under the wrong heading** (`dbt/models/presentation/README.md:50-54`). "Presentation tables aren't a source of truth, but they are still rebuilt by day" closes the microbatch section on `main`; it now sits under "Owning team". Move the new section below it.
3. **AGENTS.md's list of tests that change with a new metric or table** (line 82) doesn't name `METRIC_OWNERS` and `MODEL_OWNERS` in `tests/test_teams.py`, which fail for every new metric and every new `core_metrics` or `presentation` model. Line 44 mentions the file only for a changed owner.

## 7. Not checked

- The ClickHouse tests locally (no server).
- `make run` and the Dagster UI. That `make run FRESH=0` recovers from an old manifest, because `definitions.py` parses again when the YAML is newer, is from reading the code.
- How metrics-copilot reads the groups; that work isn't in this repo.

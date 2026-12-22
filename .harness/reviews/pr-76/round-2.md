# PR #76, round 2 review

Reviewed head: 41e2cbc7aa9d31cbe23a1eb0697398ada977a53e (branch claude/project-thread-j2sg4z).

Round 2 covers `41e2cbc`, which answers the round 1 review (`git diff 0395b8e HEAD`), plus one more read of the whole PR against `origin/main`.

## 1. Verdict

**APPROVE.** The must-fix is fixed: the API serves an owner it doesn't know, in both cases from round 1. The new test fails on round 1's `app.py`. All three suggestions are handled, and I found no regression. Two small notes in §6.

## 2. Change map

| File | Change since round 1 | Check |
|---|---|---|
| `packages/metrics_api/app.py` | `owner` is `Owner \| None`: a plain string when validated, with the team names as an `enum` in the JSON schema only. A comment says why. | Must-fix. See §3 and §4. |
| `packages/metrics_api/teams.py` | Docstring: the docs list a new team after a restart; responses pass on dbt's owner. | True (§4). |
| `tests/test_metrics_api.py` | `gross_billed_revenue` has owner `sales`; an owner outside the list is served by `/metrics` and the metric's page. | Suggestion 1, and the regression test. |
| `tests/test_teams.py` | The schema test reads the enum from `MetricSummary.owner`, since there is no `Team` schema any more. | Expected list comes from `Team`, which another test compares with dbt's manifest. |
| `docs/adr/0010-team-owners.md` | The OpenAPI bullet and the last two consequences describe the new behaviour. | True (§3). |
| `dbt/models/presentation/README.md` | The microbatch paragraph is back above "Owning team". | Suggestion 2. |
| `AGENTS.md` | The list of tests that change names `METRIC_OWNERS`/`MODEL_OWNERS`. | Suggestion 3. |

## 3. Round 1 follow-up

| Round 1 item | Status | Evidence |
|---|---|---|
| Must-fix 1: `GET /metrics` answers 500 on an unknown owner | Fixed | Both reproductions answer 200 at this head and 500 with round 1's `app.py`, on the same files (§4). |
| A test with an owner outside the list | Done | With round 1's `app.py`, `test_an_owner_this_process_does_not_know_is_still_served` fails, and so does `test_the_api_schema_lists_the_teams` (2 failed, 49 passed). Both pass at this head. |
| README, DESIGN and ADR match the behaviour | Done | `README.md:132` ("picks up dbt's new definitions without a restart") and `docs/DESIGN.md:292` ("`make dbt` updates the API without a restart") needed no edit: the running API served the new owner after `make dbt ARGS=parse`. ADR-0010's "Its docs list a new team after a restart" is also what I saw. |
| Suggestion 1: API test for `gross_billed_revenue` | Done | `test_a_metric_has_its_teams_name_as_owner` |
| Suggestion 2: paragraph under the wrong heading | Done | `dbt/models/presentation/README.md:50` |
| Suggestion 3: AGENTS.md's list of tests | Done | `AGENTS.md:82` |

## 4. The API, run with `make api API_PORT=8101`

A new API process for each row, except that "new team" changes the files under a running one. "Round 1" is the same steps with `app.py` from `0395b8e`.

- **Old artifacts:** `manifest.json` and `semantic_manifest.json` parsed from `origin/main`'s dbt project, put in `dbt/target` before the start. Every owner is `ajay`.
- **New team:** with the API running, I added `support` to `_teams.yml`, gave it one metric and ran `make dbt ARGS=parse`. The metric was `net_revenue` (round 1 used `refunds`).

| Case | Path | This head | Round 1 |
|---|---|---|---|
| Old artifacts | `/metrics`, `/metrics/net_revenue`, `/metrics/refunds`, `/metrics?search=NR` | 200, owner `ajay` on all 15 | 500 |
| New team | `/metrics`, `/metrics/net_revenue`, `/metrics?search=NR` | 200; finance 7, growth 4, sales 3, support 1 | 500 |
| New team | `/metrics/refunds` | 200 | 200 |
| Both | `/health`, `/dimensions`, `/openapi.json` | 200 | 200 |

`/openapi.json`, `MetricSummary.owner`:

- At this head: `anyOf: [{"type": "string", "enum": ["finance", "growth", "product", "sales"]}, {"type": "null"}]`. `MetricDetail.owner` is the same.
- New team, before a restart: the same four teams. After a restart: `support` is listed too.

With the PR's own files:

- `/health` is `ok`, with 15 metrics: finance 8, growth 4, sales 3. `/metrics/gross_billed_revenue` has owner `sales`.
- `POST /query/run`, `net_revenue` and `gross_billed_revenue` by day, 2026-11-02 to 11-04: 8.78 / 8.78 and 41.29 / 49.00, no row for 11-04. `make sql` on `presentation.daily_revenue` gives the same.

## 5. What I ran

- `make lint`: passed, exit 0.
- `.venv/bin/python -m pytest -n0 -q tests/test_teams.py tests/test_metrics_api.py`: 51 passed.
- `make test`: `246 passed, 27 skipped in 214.91s`. Round 1 had 244; the two new ones are in `tests/test_metrics_api.py`. The 27 are the ClickHouse tests: there is no server here, so they didn't run.
- CI's `test` check on this head: success.
- The checks in §3 and §4. I restored every file and `dbt/target`, and stopped the API processes I started.

## 6. Must-fix and notes

Must-fix: none.

Notes (non-blocking):

1. **The published schema is stricter than the responses** (`packages/metrics_api/app.py:105`). It lists `owner` as a closed `enum`, but a response can hold another value, so a client generated from `/openapi.json` that validates enums could reject one. The code comment and ADR-0010 explain this; the field's description, which is all an API user sees, doesn't. A few words there would do.
2. **The regression test assumes `marketing` isn't a team** (`tests/test_metrics_api.py:111`). If a `marketing` team is added later, the test still passes but no longer tests an unknown owner. A name no team would have, such as `not_a_team`, avoids that.

## 7. Not checked

- The ClickHouse tests locally (no server).
- `make run` and the Dagster UI.
- How metrics-copilot reads the groups; that work isn't in this repo.

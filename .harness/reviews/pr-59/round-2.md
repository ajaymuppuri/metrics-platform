# PR #59, round 2 review

Reviewed head: `17f8fe5b1ac493b9b99a58d15fffd1b2346cb59b` (branch `claude/project-thread-cozoe4`). No issue or epic: the PR description's "What changed" bullets are the acceptance criteria. New since round 1: `024434b` (round-1 must-fix) and `17f8fe5` (harness-review workflow, added at Ajay's request).

## 1. Verdict

**APPROVE.** The round-1 must-fix is fixed (the three missing tests are named and a grep recipe covers the rest), and the new workflow is byte-identical to the agents-harness copy and already set `harness/review` to pending on this head.

## 2. Change map

| File | What it does now |
|---|---|
| `AGENTS.md` (lines 79-80) | "When planning, also decide" gains: (1) who else writes into or deletes from `data/landing/` and the lake, and who owns each folder; (2) the tests and fixtures that list every table, metric or tool, now including `DAILY_ROWS`/`FULL_ROWS`, `EVERY_TABLE`, the `daily` set, and `grep -rn chargebacks tests/` for the rest. |
| `.github/workflows/harness-review.yml` (new) | On a PR push, sets `harness/review` pending on the head (unless a marker review of that commit already exists); on an OWNER review whose body starts with `<!-- harness:reviewer`, sets success/failure from the marker's verdict. |
| `docs/STRUCTURE.md` (line 79) | Lists the new workflow under `.github/workflows/`. |

## 3. Flow

```mermaid
flowchart TD
  A[push to PR branch<br/>pull_request: synchronize] --> C{marker review of<br/>this SHA exists?}
  C -- yes --> S0[skip: Already reviewed]
  C -- no --> P[harness/review = pending]
  R[reviewer posts review<br/>pull_request_review: submitted] --> F{OWNER and body starts<br/>with harness:reviewer?}
  F -- no --> X[job skipped]
  F -- yes --> V{verdict in first line}
  V -- approve --> OK[success: Approved in round k]
  V -- changes-needed --> NF[failure: n must-fix in round k]
  V -- needs-ajay --> NA[failure: Decision needed from Ajay]
  V -- none/typo --> NO[no status change, stays pending]
```

All of it is new in this PR. Both jobs share the concurrency group `harness-review-<pr>` (no cancel), so a push's pending can't land after the verdict for the same commit.

## 4. Tests

| File | Passed | Failed | Skipped |
|---|---|---|---|
| tests/test_analysis_doc.py | 1 | 0 | 0 |
| tests/test_auto_refresh.py | 14 | 0 | 0 |
| tests/test_base_models.py | 7 | 0 | 0 |
| tests/test_clickhouse_replace_partition.py | 0 | 0 | 8 |
| tests/test_clickhouse_sink.py | 0 | 0 | 19 |
| tests/test_core_metrics.py | 15 | 0 | 0 |
| tests/test_dbt_ducklake.py | 10 | 0 | 0 |
| tests/test_fresh.py | 10 | 0 | 0 |
| tests/test_generator.py | 36 | 0 | 0 |
| tests/test_landing.py | 5 | 0 | 0 |
| tests/test_landing_sensor.py | 14 | 0 | 0 |
| tests/test_mcp_server.py | 12 | 0 | 0 |
| tests/test_metrics_api.py | 39 | 0 | 0 |
| tests/test_orchestration.py | 8 | 0 | 0 |
| tests/test_presentation_revenue.py | 4 | 0 | 0 |
| tests/test_raw_loading.py | 6 | 0 | 0 |
| tests/test_services_stop.py | 8 | 0 | 0 |

`make test`: `All checks passed!`, `README.md package table is up to date.`, `189 passed, 27 skipped, 635 warnings in 217.63s`. All 27 skips are ClickHouse tests (no server on 8123); this PR doesn't touch ClickHouse. Nothing in `make test` reads the changed files.

## 5. What I ran

### The workflow is the agents-harness copy

```
$ git -C agents-harness rev-parse --short origin/claude/project-thread-cozoe4
5cd6d60
$ git show origin/claude/project-thread-cozoe4:plugins/harness/workflows/harness-review.yml | sha256sum
368150070e0fe458d795627c0216d66ac8d29d048712707ba52b362005141718
$ sha256sum .github/workflows/harness-review.yml
368150070e0fe458d795627c0216d66ac8d29d048712707ba52b362005141718
$ git -C exp-assignments show origin/main:.github/workflows/harness-review.yml | sha256sum
368150070e0fe458d795627c0216d66ac8d29d048712707ba52b362005141718
```

### The push of 17f8fe5 set harness/review pending

```
$ gh api "repos/ajaymuppuri/metrics-platform/actions/runs?branch=claude/project-thread-cozoe4"
50490336347  harness-review  pull_request  17f8fe5  completed  success
50490336267  CI              pull_request  17f8fe5  completed  success
$ gh api repos/ajaymuppuri/metrics-platform/commits/17f8fe5.../status
pending
harness/review  pending  Waiting for the harness reviewer
```

### The round-1 names exist where AGENTS.md says

```
tests/test_raw_loading.py:25:DAILY_ROWS = {      :37:FULL_ROWS = {...}   :77: assert set(results) == set(DAILY_ROWS) | set(FULL_ROWS)
tests/test_landing_sensor.py:25:EVERY_TABLE = {   :90 and :245: assert set(ranges) == EVERY_TABLE
tests/test_fresh.py:273:    daily = {"fx_rates", "accounts", "subscriptions", "invoice_lines", "purchases"} | {
$ grep -rln chargebacks tests/    -> 15 files, incl. tests/fixtures/revenue/README.md, test_landing.py, test_base_models.py, test_clickhouse_sink.py
```

### Ruleset on main

```
$ gh api repos/ajaymuppuri/metrics-platform/rules/branches/main
required_status_checks: [{"context":"harness/review"},{"context":"test"}], strict: true
$ git rev-list --count HEAD..origin/main
0      (branch is up to date with main, as strict requires)
```

The required check is now `test`, matching the CI job name; the earlier mis-named `CI` context is gone.

## 6. Acceptance criteria

| Criterion (PR description) | | Evidence |
|---|---|---|
| AGENTS.md: who else writes into or deletes from `data/landing/` or the lake, and who owns each folder | ✅ | Round 1 checked it; unchanged since (`git diff 26e0183 HEAD -- AGENTS.md` touches only line 80) |
| AGENTS.md: tests and fixtures that list every table, metric or tool, incl. `DAILY_ROWS`/`FULL_ROWS`, `EVERY_TABLE`, `daily` set, and a grep for the rest | ✅ | "The round-1 names exist where AGENTS.md says" |
| `.github/workflows/harness-review.yml` is the same file as exp-assignments #17 and agents-harness | ✅ | "The workflow is the agents-harness copy" |
| It sets `harness/review` (pending on push, verdict on review) | ✅ | "The push of 17f8fe5 set harness/review pending"; the verdict leg is checked after this review is posted (see the final report) |
| `docs/STRUCTURE.md` lists the workflow | ✅ | `docs/STRUCTURE.md:79` |

## 7. Findings

No must-fix, suggestions or design questions.

Round 1 thread (AGENTS.md, must-fix on the incomplete list): resolved by 024434b.

## 8. Not checked

- The ClickHouse tests (no server on 8123); the PR doesn't touch ClickHouse.
- "How to run it for review" doesn't apply to docs and a workflow; the workflow runs are the live evidence.
- `docs/DESIGN.md:320`'s tree lists only `ci.yml` (not `readme-packages.yml` either); left as is since that tree predates this PR and is a sketch.
- Resolving the round-1 thread: GraphQL is refused from this environment, so I replied `Resolved:` but couldn't resolve it.

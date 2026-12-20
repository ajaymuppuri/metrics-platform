# PR #71, round 1 review

Reviewed head: 3b7b5e1f02c9c331a33a4f21dd16257ecb95d9ba (branch claude/project-thread-kozee2).

Issue #66 (API and MCP), the last part of epic #61. The contract is in ADR-0009 §10–12. There are two commits on top of `origin/main`: `9d09f10` (the issue) and `3b7b5e1` (follow-ups from PR #70's review: an ADR-0009 §7 sentence and a test rename).

## 1. Verdict

**APPROVE.** `experiment_statistics()` follows ADR-0009 §10 formula for formula:

- pooled rate and pooled SE for z;
- `math.erfc(|z|/√2)` for the p-value;
- the unpooled SE times `1.959964` for the interval;
- `diff / r_c` for the relative lift.

I recomputed every hand value in the issue independently with Python's `math` module, and all of them match to 6 places. The epic example (47/517 vs 57/483) goes through `experiment_statistics()` and gives `absolute_lift` 0.027103, `relative_lift` 0.298137 and `p_value` 0.160604.

The service runs one MetricFlow query, grouped by experiment and variant, and picks the key in Python. The `where` is always empty. The dateless second query runs only when the key isn't in the range's rows. `start` and `end` use the same `time_constraint` path as `/query/run`. `start > end` returns 422 `invalid_date_range` before any query runs. The 404 `unknown_experiment` has the same shape as `unknown_metric` (`available`).

The MCP tool calls the same function through the same `call` wrapper, and a test checks that its JSON equals the API's. Values are unrounded and there is no new dependency. README, `claude-setup.md`, DESIGN §8/§9 and STRUCTURE are updated. `make test` passes.

There are no must-fix items. I have four suggestions and one question for Ajay.

## 2. Change map

| File | What it does now |
|---|---|
| `packages/metrics_api/service.py` | `InvalidRange` (422). `list_experiments()`: one dateless query, with variants per experiment (`control` first), `visitors` (excluded left out) and `excluded_visitors`. `experiment_results(key, start, end)`: checks the range, makes one ranged query and picks the key in Python. If the key is missing, it checks the dateless counts (reused when there are no dates): unknown is a 404, known gives `no_visitors`. `_experiment_counts()`: runs `run(MetricQuery(EXPERIMENT_METRICS, group_by=(experiment, variant), start, end))` with no `where`, raises `too_many_variants` if truncated, and folds the NULL-variant row into `excluded`. `experiment_statistics()` is pure and uses the standard library only. |
| `packages/metrics_api/app.py` | `GET /experiments` (`list[ExperimentSummary]`), `GET /experiments/{key}/results` (`ExperimentResults`; `start`/`end` are `date` query params; responses 404/422/503/504). Pydantic models `ExperimentVariantCount`, `ExperimentSummary`, `VariantResult`, `Comparison`, `ExperimentResults`, and an "Experiments" tag. |
| `packages/mcp_server/server.py` | Fifth tool `get_experiment_results(experiment, start?, end?)`: `call(svc.experiment_results, experiment, _date(start), _date(end))`. The docstring explains the fractions, the reasons, open windows and peeking. One line in the server instructions. |
| `tests/test_experiment_results.py` (new) | 18 tests (see §4). |
| `tests/test_mcp_server.py` | `TOOLS` has 5 entries; a test renamed to "five". |
| `tests/test_metrics_api.py` | Tagged-endpoint set, documented error codes (2 new parametrized cases), typed schemas. |
| `tests/test_experiments.py` | Follow-up: `test_the_table_is_whole_not_partitioned` → `test_the_table_has_the_expected_columns` (PR #70's suggestion 2). |
| `docs/adr/0009-experiment-results.md` | Follow-up: §7 adds "one trial converts the visitor in every experiment whose window it falls in" (PR #70's suggestion). |
| `README.md` | API section (curl examples, the fields, units, reasons, 404, open windows); MCP section (five tools and an example question). |
| `docs/claude-setup.md` | Tool table row and an example question with the fixture's answer. |
| `docs/DESIGN.md` | §8: an endpoint row, error codes `unknown_experiment` and `invalid_date_range`, the response shape and the second query; §9: a tool row. |
| `docs/STRUCTURE.md` | service/app/server descriptions, the new test file; the two "not yet built" rows for #63/#66 are removed. |

## 3. Flow

```mermaid
flowchart TD
  R[GET /experiments/key/results?start&end<br/>or MCP get_experiment_results] --> V{start > end?}
  V -->|yes| E422[422 invalid_date_range<br/>no query]
  V -->|no| Q1[run MetricQuery: visitors, conversions, excluded<br/>group_by experiment, variant; start/end on metric_time; where = none]
  Q1 --> P[fold rows in Python:<br/>variant NULL row -> excluded]
  P --> K{key in rows?}
  K -->|yes| S
  K -->|no| Q2[dateless query, or reuse Q1 when no dates]
  Q2 --> K2{key known?}
  K2 -->|no| E404[404 unknown_experiment + available]
  K2 -->|yes| NV
  S{any non-excluded variant?} -->|no| NV[200 variants=[] comparisons=[] reason=no_visitors]
  S -->|yes| ST[experiment_statistics]
  ST -->|no control| NC[comparisons=[] reason=no_control]
  ST -->|control only| CO[comparisons=[] reason=control_only]
  ST -->|else| C[per non-control variant: lift, rel lift, pooled SE, z, p, unpooled SE, interval<br/>reason zero_variance / control_rate_zero]
```

## 4. Tests

| File | Passed | Failed | Skipped |
|---|---|---|---|
| tests/test_analysis_doc.py | 1 | 0 | 0 |
| tests/test_auto_refresh.py | 14 | 0 | 0 |
| tests/test_base_experiments.py | 5 | 0 | 0 |
| tests/test_base_models.py | 7 | 0 | 0 |
| tests/test_clickhouse_replace_partition.py | 0 | 0 | 8 |
| tests/test_clickhouse_sink.py | 0 | 0 | 19 |
| tests/test_core_metrics.py | 15 | 0 | 0 |
| tests/test_dbt_ducklake.py | 11 | 0 | 0 |
| tests/test_experiment_results.py (new) | 18 | 0 | 0 |
| tests/test_experiments.py | 7 | 0 | 0 |
| tests/test_fresh.py | 11 | 0 | 0 |
| tests/test_generator.py | 36 | 0 | 0 |
| tests/test_landing.py | 9 | 0 | 0 |
| tests/test_landing_sensor.py | 14 | 0 | 0 |
| tests/test_mcp_server.py | 12 | 0 | 0 |
| tests/test_metrics_api.py | 41 | 0 | 0 |
| tests/test_orchestration.py | 9 | 0 | 0 |
| tests/test_presentation_revenue.py | 4 | 0 | 0 |
| tests/test_raw_loading.py | 6 | 0 | 0 |
| tests/test_services_stop.py | 8 | 0 | 0 |

The per-file counts come from `pytest --co` (255 collected = 228 + 27). The 27 skips are the two ClickHouse files, because no server was running. This PR doesn't touch ClickHouse.

The new tests, checked against the issue's list:

- `test_experiments_lists_variants_and_visitors`: control 5, try_it_free 4, 9 visitors, 1 excluded, one query. Issue ✓.
- `test_results_for_the_whole_range`: every field matches my recomputation (below), and one query. Issue ✓.
- `test_rates_and_lifts_are_unrounded_fractions`: `pooled_rate` equals 2/3 to 1e-15 and SE equals √0.1. This goes beyond the issue.
- `test_results_for_a_date_range` (11-02..11-03): 2/2 vs 2/1, z −1.154701, p 0.248213, interval [−1.192952, 0.192952]. It also checks that the query carries the dates and an empty `where`. Issue ✓.
- `test_a_single_day_is_inclusive_on_both_ends` (11-04..11-04): v8 only, `no_control`. This checks that the range is inclusive and covers the top-level `no_control` path end to end.
- `test_known_key_with_nobody_in_range_is_no_visitors` (11-05..11-09): exact body, and the second query is dateless (2 queries). Issue ✓.
- `test_unknown_key_is_404`: exact error body with `available`. Issue ✓.
- `test_a_key_with_sql_in_it_is_404_and_never_reaches_a_query`: 404, one query, `where == ()`, and the key appears in no field of the query. Issue ✓.
- `test_start_after_end_is_422`: `invalid_date_range`, and no query runs. Issue ✓.
- `test_a_malformed_date_is_422`: FastAPI's own 422.
- `test_mcp_tool_returns_the_same_json_as_the_api` (whole range and a date range): `structured_content == API JSON`. Issue ✓.
- `test_mcp_tool_unknown_experiment_is_a_structured_error`.
- Statistics: `zero_variance` for 0/5 vs 0/4 (exact dict); `zero_variance` for 5/5 vs 4/4; `control_rate_zero` for 0/5 vs 1/4 with every other statistic set (I recomputed them: SE 0.210819, z 1.185854, p 0.235680, interval [−0.174345, 0.674345]); `no_control`; `control_only`; and ordering of several variants. Issue ✓.

My independent recomputation (`python3 -I`, `math` only, not the PR's code):

| Case | r_c, r_t | lift | rel | pooled | SE | z | p (erfc) | SE_u | interval |
|---|---|---|---|---|---|---|---|---|---|
| 3/5 vs 3/4 | 0.6, 0.75 | 0.15 | 0.25 | 0.666667 | 0.316228 | 0.474342 | 0.635256 | 0.308018 | [−0.453704, 0.753704] |
| 2/2 vs 1/2 | 1.0, 0.5 | −0.5 | −0.5 | 0.75 | 0.433013 | −1.154701 | 0.248213 | 0.353553 | [−1.192952, 0.192952] |
| 0/5 vs 1/4 | 0, 0.25 | 0.25 | null | 0.111111 | 0.210819 | 1.185854 | 0.235680 | 0.216506 | [−0.174345, 0.674345] |
| 47/517 vs 57/483 (epic) | 0.090909, 0.118012 | 0.027103 | 0.298137 | 0.104 | 0.019318 | 1.403043 | 0.160604 | 0.019374 | [−0.010869, 0.065076] |

All of them match the issue and the tests. The epic row matches the epic's "+2.71 points, p = 0.16" and the ADR's "relative lift 0.298". I also ran it through `experiment_statistics({"control": (517, 47), "try_it_free": (483, 57)})`: `absolute_lift` 0.027103331451157536, `relative_lift` 0.29813664596273287, `p_value` 0.16060415427775224, `reason` null.

## 5. What I ran

- `make test`: lint and format checks pass, the README table is up to date, and pytest reports **228 passed, 27 skipped, 716 warnings in 267.59s**.
- Python `math` recomputation of every hand value (table above), and the epic example through `experiment_statistics()`.
- The API on a throwaway lake. The Makefile's `make lake` would rewrite `dbt/target` in the main checkout, so I didn't use it. Instead I built the experiment fixture lake in `/tmp/pr71-lake` with the test helpers (`write_experiment_landing_and_load_raw`, then `run("dbt", "build", "--full-refresh", *EXPERIMENT_WINDOW)`). dbt artifacts went inside that folder. I started `uvicorn metrics_api.app:app --port 8101` with `METRICS_DATA_DIR=/tmp/pr71-lake METRICS_DBT_TARGET=/tmp/pr71-lake/dbt_target`, then stopped it (checked: nothing on 8101). Nothing in the main checkout's `data/` was touched.
  - `/health`: `ok`, 15 metrics.
  - `/experiments`: `[{"experiment":"pricing_button_text","variants":[control 5, try_it_free 4],"visitors":9,"excluded_visitors":1}]` 200.
  - `/experiments/pricing_button_text/results`: `absolute_lift 0.15000000000000002`, `relative_lift 0.25000000000000006`, `p_value 0.6352562959972483`, interval `[-0.45370391034260993, 0.75370391034261]` 200. Unrounded ✓.
  - `?start=2026-11-02&end=2026-11-03`: 2/2 vs 2/1, `p_value 0.24821307898992362` 200.
  - `?start=2026-11-05&end=2026-11-09`: `variants [] comparisons [] reason "no_visitors"`, excluded 0, 200.
  - `?start=2026-11-04&end=2026-11-04`: try_it_free 1/1 only, `comparisons [] reason "no_control"` 200.
  - `?start=2026-11-03` (open end): control 1/1 vs try_it_free 2/2. In the comparison, `reason "zero_variance"`, `z`/`p_value`/interval null and `relative_lift 0.0`. This is the zero_variance path on real data.
  - `?end=2026-11-01` (open start): control 3/1 vs try_it_free 1/1, p 0.248, interval [0.133, 1.200] (see suggestion 1).
  - `/experiments/checkout_color/results`: 404 `{"error":{"code":"unknown_experiment","message":…,"available":["pricing_button_text"]}}`.
  - `?start=2026-11-03&end=2026-11-02`: 422 `invalid_date_range`.
  - `/experiments/x' or '1'='1/results`: 404 `unknown_experiment`.
- Code reads:
  - `_experiment_counts` never sets `where`, and `MetricQuery.where` defaults to `()`.
  - `compile()` passes `time_constraint_start/end=_day_start(...)`, the same path `/query/run` uses, so the range is inclusive on `metric_time`. `metric_time` is `first_exposure_date` (PR #70).
  - MCP `call()` wraps `MetricsError` into the same `{"error": …}` JSON.
  - `pyproject.toml` and `uv.lock` are unchanged.

## 6. Acceptance criteria

| Criterion | Evidence |
|---|---|
| Endpoints and the MCP tool return the values above | §4 tests and my recomputation; curl output in §5; the MCP-equals-API test passes. ✓ |
| Every null case has its reason | `zero_variance`, `control_rate_zero` (per comparison), `no_control`, `control_only`, `no_visitors` (top-level): unit tests plus the API runs on 11-03.., 11-04 and 11-05..09. ✓ (on the top-level placement, see question 1) |
| The key never reaches a query string | Code path: the key is used only in `in_range.get(key)` and `key not in everything`. Tests: `where == ()` and the key appears in no field of the `MetricQuery`. ✓ |
| `make test` passes | 228 passed, 27 skipped. ✓ |
| ADR §11: `start`/`end` inclusive like `/query/run`; `start > end` 422 | The same `compile` path; the single-day test; the 422 test with no query. ✓ |
| ADR §11: the key is known if it has any exposure; second query without dates | Runs only if the key is missing from the range's rows, and reuses the first result when there are no dates. `_experiment_counts` keeps an experiment that has only excluded rows, so "any exposure" holds. ✓ |
| ADR §11: units are unrounded fractions | Raw floats in the JSON (`0.15000000000000002`). ✓ |
| ADR §12: MCP calls the same function, same JSON | `call(svc.experiment_results, …)`; equality test. ✓ |
| No new dependency | `pyproject.toml` and `uv.lock` are untouched; only `math` is imported. ✓ |
| Docs: README, claude-setup.md, DESIGN §8/§9 | All updated, plus STRUCTURE. ✓ |
| Follow-up commit | ADR §7 sentence matches PR #70's suggestion; the test rename matches what the test checks. ✓ |

## 7. Findings

### Must-fix

None.

### Suggestions

1. **The Wald interval can leave [−1, 1] and disagree with the p-value on tiny samples** (`packages/metrics_api/service.py:556`). With `end=2026-11-01` (control 1/3, try_it_free 1/1) the interval is [0.133, 1.200]. It excludes 0 while p = 0.248, and its upper bound is above the largest possible lift. With 0/5 vs 4/4 the unpooled SE is 0, so the interval is the single point [1.0, 1.0] while p = 0.0027. This is exactly the formula ADR-0009 §10 fixes (pooled SE for p, unpooled SE for the interval), so it isn't a bug, and at the epic's volume (≈500 per arm) it doesn't matter. A sentence in ADR-0009 "Known limits" (and perhaps the tool docstring) would stop Claude from reading such an interval as significant: on small samples the interval and the p-value can disagree, and the p-value is the test. Clamping or a Wilson/Newcombe interval would change the ADR and isn't needed here.
2. **No test for "every visitor in range is excluded"**. ADR §11 names this case ("or whose visitors in range are all excluded"). The code handles it, because the NULL-variant row creates the entry with empty `variants`, giving `no_visitors` with a non-zero `excluded_visitors`. No fixture day isolates v5, though: 11-02 also has v7 and v4. A unit-level test could monkeypatch `_experiment_counts`, or the case could go into a later fixture change.
3. **`too_many_variants` is undocumented and returns 400** (`service.py:462`). It isn't in DESIGN §8's error-code list, and the base `MetricsError` status is 400, which suggests a bad request although it's a capacity limit. It can only trigger beyond 1,000 experiment×variant rows. Either add it to the list or give it a 5xx status.
4. **ROADMAP ticks.** The epic section ticks only #62. After this last part merges, ticking #63–#66 (or the epic heading) would match how earlier epics are marked. This isn't required by this issue.

### Questions for Ajay

1. **Where `no_control` and `control_only` live.** ADR-0009 §10's table says that for these reasons "every comparison" is null. The PR returns `comparisons: []` with a top-level `reason`, the same shape §11 fixes for `no_visitors`. I read this as consistent: with no control, or nothing to compare control with, there is no comparison to fill with nulls, and the reason is still there. DESIGN §8 now documents the shape exactly. If you'd rather have, for `no_control`, one comparison per variant with null statistics and the reason inside, that's a small change. Otherwise a one-line ADR wording tweak ("no comparisons; top-level `reason`") would remove the ambiguity.

## 8. Not checked

- The epic's end-to-end check with the exp-assignments app (`make simulate VISITORS=1000` → 517/47 vs 483/57) and Claude's `get_experiment_results` on that data. That needs the other repo and Ajay's machine. The numbers themselves are verified through `experiment_statistics()` above.
- Dagster and `make run`: this PR doesn't touch them, and I didn't start them.
- ClickHouse tests: they were skipped because no server was running, and this PR doesn't touch ClickHouse.
- Registering the MCP server with a real Claude client. It was checked only in-process through the MCP `Client` in the tests.

# PR #72, round 1 review

Reviewed head: 022ce4dd55ba1a7757244bd03db92c6eea9b43da (branch claude/project-thread-kozee2).

This PR has only docs follow-ups for epic #61, from the reviews of PRs #70 and #71. It is one commit (`022ce4d`) that changes 3 files.

## 1. Verdict

**APPROVE.** I checked each statement against the code, and every one is correct. There are no must-fix items. I have one wording suggestion.

## 2. Change map

| File | What it does now |
|---|---|
| `docs/ROADMAP.md` | Ticks #63 to #66. |
| `docs/adr/0009-experiment-results.md` | §10 table: `no_control` and `control_only` give an empty `comparisons` and a top-level `reason`. Known limits: a new "Small samples" bullet. |
| `docs/DESIGN.md` | §8 error codes: adds `too_many_variants` (400). |

## 3. Statements checked

| Statement | Evidence |
|---|---|
| #63 to #66 are done | `gh api .../issues/{63,64,65,66} --jq .state` returns `closed` for all four. ✓ |
| `no_control` / `control_only` give empty `comparisons` and a top-level `reason` | `experiment_statistics()` (`service.py:534-537`) returns `[], "no_control"` and `[], "control_only"`. The docstring says the same. ✓ |
| `too_many_variants` is 400 and fires when there are more experiment×variant rows than the cap | `_experiment_counts` raises plain `MetricsError("too_many_variants", …)` when `result.truncated` (`service.py:460-464`). `MetricsError.status = 400` (`service.py:57`). `app.py:337-339` maps `exc.status` to the HTTP code. The cap is `METRICS_MAX_ROWS`. ✓ |
| The interval uses the unpooled SE and the p-value uses the pooled SE | `se` (pooled) gives `z` and `p_value`, and `se_u` (unpooled) times `Z_95` gives the bounds (`service.py:548-557`). ✓ |
| On small samples they can disagree: the interval can be clear of 0, or go past ±1, while p > 0.05 | This is what PR #71's review saw: 1/3 vs 1/1 gives [0.133, 1.200] with p = 0.248. ✓ |
| A zero-width interval is possible | `se_u = 0` whenever each rate is 0 or 1. When the pooled SE is not 0, the interval is a point: 0/5 vs 4/4 gives [1.0, 1.0]. ✓ (wording, see suggestion 1) |

## 4. Tests

The PR changes docs only, so I didn't run `make test`; CI runs it.

## 5. Findings

### Must-fix

None.

### Suggestions

1. **"a zero-width interval when both rates are 0 or 1"** (ADR-0009, Known limits). If both rates are 0, or both are 1, the pooled SE is 0 as well. That is `zero_variance`, so the interval is null, not zero-width. The zero-width case needs one rate at 0 and the other at 1. A more precise wording: "a zero-width interval when one rate is 0 and the other 1".

## 6. Not checked

- `make test`: not run, because the PR is docs only and CI runs it.
- ClickHouse, Dagster and the API: not touched, and not started.

## Applied with this report

The suggestion above is applied in the commit that adds this report: the ADR now says the zero-width interval happens when one rate is 0 and the other 1.

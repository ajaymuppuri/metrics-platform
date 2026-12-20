# PR #67, round 2 review

Reviewed head: 96a565f59dc0c9ef4c3f734959232692c869832b (branch claude/project-thread-kozee2).

Issue #62, part of epic #61. Docs only. New since round 1 (456ccf1): `96a565f Docs: README warns that make run and lake-reset delete the app's events; cite the sink for daily-only copies` (plus the round-1 review file, 9e9bc42).

## 1. Verdict

**APPROVE.** The round-1 must-fix is fixed: README.md:78 now says that `make run` (FRESH=1) deletes the exp-assignments app's `exposures` and `conversions`, and to stop the app or move its `EVENTS_DIR` before `make run` or `make lake-reset`, so ADR-0009's "The README says so too" is true. 96a565f also takes suggestions 1 and 4 and changes nothing else. ADR-0009 doesn't contradict #66's "0/5 vs 0/4 gives `zero_variance`".

## 2. Change map

Changes in 96a565f only (the rest is as in round 1):

| File | What it does now |
|---|---|
| `README.md` (line 78, "Run") | New sentence: the landing files `make run` deletes include `data/landing/exposures/` and `data/landing/conversions/` from the exp-assignments app (ADR-0009); stop the app or point its `EVENTS_DIR` elsewhere before `make run` or `make lake-reset`. |
| `docs/adr/0009-experiment-results.md` (line 53) | The no-ClickHouse-copy reason cites `packages/orchestration/clickhouse_sink.py` instead of ADR-0007 (round-1 suggestion 1). |
| `docs/DESIGN.md` (line 292) | `no_visitors` now also covers "or only excluded ones" (round-1 suggestion 4), matching ADR decision 11 and #66. |

## 3. Flow

Omitted: docs only, no runtime change.

## 4. Tests

`make test`: `All checks passed!`, `README.md package table is up to date.`, `189 passed, 27 skipped, 633 warnings in 215.16s (0:03:35)`. The 27 skips are the ClickHouse tests (no server on 8123); this PR doesn't touch ClickHouse. No test reads the changed files.

## 5. What I ran

### What changed since round 1

```
$ git diff 456ccf1 96a565f --stat
 .harness/reviews/pr-67/round-1.md   | 122 ++++++++++++++++++++++++++++++++++++
 README.md                           |   2 +-
 docs/DESIGN.md                      |   2 +-
 docs/adr/0009-experiment-results.md |   2 +-
$ git diff origin/main...HEAD --stat
 .harness/reviews/pr-67/round-1.md   | 122 +++++++
 AGENTS.md                           |   2 +-
 README.md                           |   2 +-
 docs/DESIGN.md                      |  20 +++++
 docs/ROADMAP.md                     |  19 +++++
 docs/STRUCTURE.md                   |   8 +-
 docs/adr/0009-experiment-results.md | 142 ++++++++++
```

Same files as round 1 plus README.md and the review file; AGENTS.md, ROADMAP.md, STRUCTURE.md unchanged since round 1.

### The README now backs the ADR

```
$ grep -n "exp-assignments\|EVENTS_DIR" README.md
78: ... The landing files it deletes include the exposures and conversions that the exp-assignments app writes into `data/landing/exposures/` and `data/landing/conversions/` (ADR-0009): stop the app, or point its `EVENTS_DIR` elsewhere, before `make run` or `make lake-reset`. ...
$ sed -n 106p docs/adr/0009-experiment-results.md
`make run` (with the default `FRESH=1`) and `make lake-reset` wipe `data/landing/`, including `exposures` and `conversions`. Stop the app, or point its `EVENTS_DIR` elsewhere, first. The README says so too.
```

### 0/5 vs 0/4 against #66

```
$ gh api repos/ajaymuppuri/metrics-platform/issues/66 --jq .body | grep -n "0/5"
23:- Statistics unit tests: 0/5 vs 0/4 gives `zero_variance`; 0/5 vs 1/4 gives `relative_lift` null with `control_rate_zero` and the other statistics set; ...
```

ADR decision 10 (lines 87-92): `zero_variance` when the pooled SE is 0 (nulls z, p-value, interval); `control_rate_zero` when the control rate is 0 (nulls the relative lift only). For 0/5 vs 0/4 the pooled p = 0, SE = 0, so `zero_variance` applies; nothing in the ADR says `control_rate_zero` wins or is reported instead. No contradiction. The ADR doesn't spell out precedence, but #66 does (see suggestions).

## 6. Acceptance criteria

| Criterion (#62) | | Evidence |
|---|---|---|
| ADR-0009 states every decision of the epic (incl. folder ownership, limits, landing contract, attribution) | ✅ | Round 1, decision by decision; decision 6 text changed only in its citation |
| ... `make run` (FRESH=1) and `make lake-reset` delete the app's events | ✅ | ADR decision 13 (line 106) and README.md:78 |
| DESIGN.md §3, §5, §6, §8, §9 | ✅ | Round 1; §8 now includes the all-excluded `no_visitors` case |
| STRUCTURE.md, ROADMAP.md entries | ✅ | Round 1; unchanged |
| AGENTS.md exception for app-owned tables | ✅ | Round 1; unchanged |
| `make test` passes | ✅ | 189 passed, 27 skipped (ClickHouse) |

## 7. Findings

### Must-fix

None.

### Suggestions

1. ADR-0009 decision 10 table: one line saying that when the pooled SE is 0 the reason is `zero_variance` (even if the control rate is also 0) would put #66's 0/5 vs 0/4 rule in the ADR itself. Optional: #66 already settles it.
2. README.md:230's `make lake-reset` row (and `make reset`, which runs it) still says only "landing files"; the line-78 sentence covers it, so this is just for a reader who only scans the command table.
3. Round-1 suggestions 2 (spell out the header lines) and 3 (mark the DESIGN.md paragraphs as planned) are still open; neither is required.

Round 1 must-fix (ADR "The README says so too"): resolved by 96a565f.

## 8. Not checked

- The ClickHouse tests (no server on 8123); the PR doesn't touch ClickHouse.
- "How to run it for review" doesn't apply to a docs-only PR.
- The exp-assignments side of the contract: not read.

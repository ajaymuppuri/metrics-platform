# PR #67, round 1 review

Reviewed head: 456ccf175a530be44ff51a6d1d19011cfe15a1e0 (branch claude/project-thread-kozee2).

Issue #62, part of epic #61. Docs only: one commit, `456ccf1 Add ADR-0009 experiment results and align design docs (#62)`.

## 1. Verdict

**CHANGES-NEEDED (1 must-fix).** ADR-0009 records decisions 1-14 faithfully: numbers, formulas, reason names, units, attribution bounds, the 168 h window, the `control` baseline, the column/header order and the landing path all match the epic and #63-#66. Nothing contradicts a sub-issue. One statement is false today: ADR-0009 decision 13 says "The README says so too", but the README doesn't mention the app or that `make run`/`make lake-reset` delete its files, and no sub-issue clearly owns adding it.

## 2. Change map

| File | What it does now |
|---|---|
| `docs/adr/0009-experiment-results.md` (new, 142 lines) | Decisions 1-14 as sections; data model table; known limits (peeking, several variants without correction, open windows, late restatements, no SRM check, one conversion event); alternatives; consequences. |
| `docs/DESIGN.md` §3 (lines 88-97) | New subsection "Experiment events": the two app tables, time format, atomic writes, folder owners, header-only files, the `make run`/`lake-reset` warning. |
| `docs/DESIGN.md` §5 (line 155) | The five new tables; `experiment_visitors` as a whole table, no ClickHouse copy, the 168 h rule. |
| `docs/DESIGN.md` §6 (line 205) | The second semantic model, its four metrics, measure-expression exclusion, meta. |
| `docs/DESIGN.md` §8 (line 292), §9 (line 311), §15 | The two endpoints and their errors/units; the fifth MCP tool; ADR-0009 link. |
| `docs/STRUCTURE.md` | `data/landing/` row names both owners; the wipe note says the app's folders go too; four "Planned" rows for #63-#66. |
| `docs/ROADMAP.md` | New "Experiment results (epic #61)" section: #62-#66 in order, epic acceptance, out of scope. |
| `AGENTS.md` (line 52) | The "every daily table has a landing file" rule gets the app-owned-tables exception. |

## 3. Flow

Omitted: docs only, no runtime change.

## 4. Tests

`make test`: `All checks passed!`, `README.md package table is up to date.`, `189 passed, 27 skipped, 633 warnings in 212.36s (0:03:32)`. The 27 skips are the ClickHouse tests (no server on 8123); this PR doesn't touch ClickHouse. No test reads the changed files.

## 5. What I ran

### Epic, issue, sub-issues and diff

```
$ gh api repos/ajaymuppuri/metrics-platform/issues/{61,62,63,64,65,66} --jq .body
$ git diff --stat origin/main...HEAD
 AGENTS.md                           |   2 +-
 docs/DESIGN.md                      |  20 +++++
 docs/ROADMAP.md                     |  19 +++++
 docs/STRUCTURE.md                   |   8 +-
 docs/adr/0009-experiment-results.md | 142 ++++++++++++++++++++++++++++++++++++
```

### The example numbers in the ADR are consistent

control 47/517 = 0.090909, try_it_free 57/483 = 0.118012; diff 0.027103 (the "+2.71 points" / `0.0271`); relative 0.027103/0.090909 = 0.298 (the ADR's `0.298`). Pooled p = 104/1000 = 0.104; SE = sqrt(0.104 x 0.896 x (1/517 + 1/483)) = sqrt(0.093184 x 0.0040045) = 0.019317; z = 1.4031; erfc(1.4031/sqrt 2) = 0.1606, the "p = 0.16".

### Code facts the docs rely on

```
$ grep -c '"daily"\|"full"' in RAW_TABLES (packages/orchestration/raw_loader.py)  -> 12 entries ("the twelve revenue tables of ADR-0008")
packages/orchestration/definitions.py:130  REFRESH_WHOLE_TABLE = any_deps_updated().since_last_handled() & ~any_deps_in_progress() & ~in_progress()
                                           (comment above it: no "missing parents" check)   -> AGENTS.md/ADR claim holds
packages/orchestration/clickhouse_sink.py:87  "The core_metrics tables to copy: every microbatch (daily) model in that layer."
Makefile:237  lake-reset: rm -rf $(DATA)/landing ...      -> deletes the app's folders too, as stated
Makefile:217/222  `ls -A $(DATA)/landing` checks             -> today they see every folder, as the ADR's "before this" says
packages/metrics_api/service.py:130  "`start` and `end` are inclusive days on `metric_time`."   -> "as /query/run treats them" holds
packages/mcp_server/server.py: four @server.tool                -> "a fifth tool" is right
$ grep -n "EVENTS_DIR\|exp-assignments\|lake-reset" README.md
230:| `make lake-reset` | Delete the lake (landing files, DuckLake tables, catalog); ... |   (no mention of the app's files)
```

## 6. Acceptance criteria

| Criterion (#62) | | Evidence |
|---|---|---|
| ADR-0009 states every decision of the epic | ✅ | Checked one by one (below) |
| ... the folder ownership | ✅ | ADR decision 2 table (lines 33-38); DESIGN.md:97; STRUCTURE.md `data/landing/` row |
| ... the known limits (peeking, several variants without correction, open windows) | ✅ | ADR "Known limits" |
| ... landing contract: tables, columns, `%Y-%m-%dT%H:%M:%SZ` UTC, folder per UTC day, atomic writes, header-only batch | ✅ | ADR decision 1 (lines 15-28); column order matches #63's header lines |
| ... attribution `first_exposure_time <= trial_time < first_exposure_time + 168 hours` | ✅ | ADR decision 7; DESIGN.md:155 |
| ... `make run` (FRESH=1) and `make lake-reset` delete the app's events | ⚠️ | ADR decision 13 states it, but adds "The README says so too", which is false (must-fix 1) |
| DESIGN.md §3, §5, §6, §8, §9 | ✅ | Lines 88-97, 155, 205, 292, 311; §15 link |
| STRUCTURE.md, ROADMAP.md entries | ✅ | Planned rows #63-#66; ROADMAP epic section |
| AGENTS.md exception for app-owned tables | ✅ | AGENTS.md:52, wording follows #62 including the `REFRESH_WHOLE_TABLE` reason and the future-daily-model caveat |
| `make test` passes | ✅ | 189 passed, 27 skipped (ClickHouse) |

Decision-by-decision against the epic:

| # | Epic | ADR-0009 | |
|---|---|---|---|
| 1 | two daily raw tables, path `data/landing/<table>/event_date=<UTC day>/batch-NNNN.csv`, one line each in `RAW_TABLES`, late after-midnight batches | decision 1 | ✅ |
| 2 | generator owns revenue tables only; numbering, undrop, status, empty checks | decision 2 | ✅ |
| 3 | header-only files from `generate`/`fixture`, not `drop`; why; day with neither file harmless | decision 3 | ✅ |
| 4 | no registry; `control` baseline | decision 4 | ✅ |
| 5 | microbatch, dedupe on `event_id`, `strptime(..., '%Y-%m-%dT%H:%M:%SZ')`, plain UTC timestamp, `event_time::date = event_date` test | decision 5 | ✅ |
| 6 | whole table, reruns from scratch, no ClickHouse copy | decision 6 | ✅ |
| 7 | `<=` / `< +168 hours`, once, same second counts, earlier trial doesn't, open windows documented not filtered | decision 7 (adds `converted_time` = earliest, ghosts ignored; both consistent with #65) | ✅ |
| 8 | `variant` NULL, `excluded = true`, fourth metric | decision 8 | ✅ |
| 9 | four metrics, three `case` expressions verbatim, `agg: sum`, entity `experiment_visitor`, `metric_time` = first exposure date, dims, meta owner ajay / certified / synonyms / no currency | decision 9 (entity expr `experiment \|\| ':' \|\| visitor_id` from #65) | ✅ |
| 10 | two-sided, 95%, z = 1.959964, `math.erfc(\|z\|/sqrt(2))`, pooled SE for p, unpooled for interval, no dependency, four null reasons | decision 10 (reason names match #66) | ✅ |
| 11 | endpoints, units (`0.0271`, `0.298`), inclusive dates, 422, known key = any exposure, second query, `no_visitors` with empty lists and excluded count, key picked in Python, 404 `unknown_experiment` | decision 11 | ✅ |
| 12 | fifth MCP tool, same service fn, in-process | decision 12 | ✅ |
| 13 | wipe deletes app events; documented in README and ADR | decision 13 | ⚠️ README part not done |
| 14 | ADR records it all including the contract | decision 14 | ✅ |

## 7. Findings

### Must-fix

1. **`docs/adr/0009-experiment-results.md:106`: "The README says so too." is false.** The README (lines 78, 191, 230) says `make run`/`make lake-reset` delete "the landing files" but nothing about the exp-assignments app, `exposures`/`conversions` or `EVENTS_DIR`. Epic decision 13 says this is "Documented in the README and the ADR", and none of #63-#66 lists it (#63 only names "the generator section of the README"). Fix: add a sentence to the README (line 78 and/or the `make lake-reset` row at 230, e.g. "including the exp-assignments app's `exposures` and `conversions`; stop the app or point its `EVENTS_DIR` elsewhere first"), which fits this docs-only PR; or reword the ADR to say which PR adds it and add that to that sub-issue.

### Suggestions

1. `docs/adr/0009-experiment-results.md:53`: "ADR-0007 copies daily `core_metrics` tables only". ADR-0007 itself says "Each `core_metrics` table gets a Dagster asset ..."; the daily-only rule is in the code (`packages/orchestration/clickhouse_sink.py:87`, `definitions.py:26`). Cite the code, or say "the ClickHouse sink copies daily tables only (ADR-0007, `clickhouse_sink.py`)".
2. `docs/adr/0009-experiment-results.md:42` says "with the app's exact headers" without writing them; the column table at lines 19-20 is in the right order. One line, e.g. "the header lines are the columns above in that order (`event_id,event_time,experiment,variant,visitor_id` and `event_id,event_time,visitor_id,event_name`)", makes the contract explicit for exp-assignments.
3. DESIGN.md:97, :155, :205, :292, :311 and AGENTS.md:52 describe the experiment tables, ownership checks, endpoints and tool in the present tense, while none exist until #63-#66 (STRUCTURE.md's "Planned" rows do mark them). A short "(planned, #63-#66)" in each DESIGN paragraph header would keep "what exists today" accurate for an agent reading DESIGN.md before the code lands. AGENTS.md:52's "The generator writes their header-only file only into the days it generates" is likewise only true after #63.
4. DESIGN.md:292 lists the `no_visitors` case as "a known key with no visitors in range" but omits "or whose visitors in range are all excluded" (ADR decision 11 and the epic have it).
5. `docs/ROADMAP.md:48` marks #62 ✅ before merge. This matches how epic #25's entries were written, so fine if that's the convention.

### Design questions for Ajay

1. ADR decision 10's table (line 89): with 0 conversions in both control and the variant (the #66 unit test "0/5 vs 0/4 gives `zero_variance`"), the control rate is also 0, so `control_rate_zero` applies too. With one `reason` per comparison, which wins? Suggest stating that `zero_variance` takes precedence (and the relative lift is null as well), so #66 doesn't have to decide it.

## 8. Not checked

- The ClickHouse tests (no server on 8123); the PR doesn't touch ClickHouse.
- "How to run it for review" (lake, API, Dagster) doesn't apply to a docs-only PR.
- The exp-assignments side of the contract (its #6 and #8): not read; I compared only against epic #61 and #62-#66.
- `docs/DESIGN.md` §10 repository tree and §14 risks were not updated; neither is asked for by #62.

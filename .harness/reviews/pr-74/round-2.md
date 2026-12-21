# PR #74, round 2 review

Reviewed head: e49d7418c0bcfb7a8f84f3604061720c639dca2f (branch claude/project-thread-ko6xr3).

Round 2 covers `e49d741`, which answers the round 1 review (`git diff 04acd93 HEAD`): the first-item comment under a key with an inline comment, the hook in worktrees without `.pre-commit-config.yaml`, and notes 1, 2 and 5.

## 1. Verdict

**APPROVE.** Both must-fix items are fixed. The fix holds on the edge cases I tried, and nothing regressed. `make lint`, the sort tests and the full `make test` pass.

## 2. Change map

| File | Change | Check |
|---|---|---|
| `scripts/sort_dbt_yaml.py` | `take_before_first` splits the key's inline-comment token: the first line stays on the key, the lines below go with the first item. `seq.ca.comment[0]` gets the same short token. `main()` catches `YAMLError` and `ValueError`, prints `path: message`, carries on with the other files and returns 1. The docstring says the files get ruamel's layout, and the `--check` hint says `make format` also fixes indentation. | Must-fix 1 and notes 1 and 2. See §3 and §4. |
| `Makefile` | `hooks` runs `pre-commit install --allow-missing-config`. | Must-fix 2. See §5. |
| `.pre-commit-config.yaml` | Comment explains `--allow-missing-config`. | Matches the behaviour. |
| `AGENTS.md` | Says the shared hook starts from the main checkout's `.venv`, and what to do if `pre-commit` isn't found. | Note 5. |
| `tests/test_sort_dbt_yaml.py` | New test: a comment under `columns:  # the columns` moves with its item. | Hand-written expected output. It fails on the round 1 script (I ran the old script on the same input: `# about b` stayed above `a`). |

No file under `dbt/` changed in this commit (`git diff --stat 04acd93 HEAD -- dbt/` is empty).

## 3. The sort script, reproducers and edge cases

I ran `sorted_text` on each input below, then again on its output (idempotence), and checked that every comment line is still there.

| Case | Result |
|---|---|
| Round 1 top-level reproducer (`models:  # the models`, `# about b` above `b`) | `# about b` moves with `b` to second place. |
| Round 1 nested reproducer (`columns:  # in SQL order`) | Same, correct. |
| Reverse, top level and nested: the commented item moves into first place under an inline-commented key | The comment ends up between the key and the first item. |
| Both items commented, under an inline-commented key | Each comment stays with its item. |
| A block of comments with a blank line inside it | The whole block moves with its item, the same as without an inline comment. |
| Key with an inline comment and only a blank line below | The blank line stays under the key. |
| Inline comment, blank line, comment, item | The blank line stays under the key; the comment moves with the item. |
| Key with an inline comment and nothing below (`models:  # none yet`, then the next key) | Unchanged. |
| `models: []  # none` | Unchanged. |
| Inline-commented sections out of order (`metrics:` before `models:`) | Sections reorder; each keeps its inline comment; inner comments move with their items. |
| `semantic_models` with inline-commented `dimensions:` and `measures:` | Both sorted, comments with their items. |
| `data_tests:  # order kept` with a comment above the first test | Order and comment unchanged. |
| A single item under an inline-commented key, with nested columns | Comment stays; nested list sorted. |
| An inline-commented key followed by a trailing comment at end of file | Correct; the trailing comment stays last. |

Every case was idempotent and kept every comment line.

## 4. Error handling in `main()`

```
$ python scripts/sort_dbt_yaml.py --check badorder.yml      # version last, sections out of order
badorder.yml: put `version: 2` first and the sections after it in this order: sources, models, semantic_models, metrics
rc=1
$ python scripts/sort_dbt_yaml.py --check multi.yml         # two documents
multi.yml: expected a single document in the stream ... but found another document ...
rc=1
$ python scripts/sort_dbt_yaml.py --check broken.yml        # unclosed flow list
broken.yml: while parsing a flow node ...
rc=1
$ python scripts/sort_dbt_yaml.py --check badorder.yml unsorted.yml
badorder.yml: put `version: 2` first ...
Not sorted: unsorted.yml
Run `make format` to sort them (it also fixes their indentation).
rc=1
$ python scripts/sort_dbt_yaml.py badorder.yml unsorted2.yml   # format mode
badorder.yml: put `version: 2` first ...
Sorted: unsorted2.yml
rc=1
```

Each error names the file, no traceback, exit 1. In format mode the good file is still sorted and the run still exits 1.

## 5. The hook

`make hooks` in this checkout reinstalls the hook; it now carries `--skip-on-missing-config`. In a detached worktree of `origin/main` (no `.pre-commit-config.yaml`), a commit goes through:

```
$ git worktree add --detach /tmp/rev-main origin/main
$ cd /tmp/rev-main && echo x >> README.md && git commit -qam test
`.pre-commit-config.yaml` config file not found. Skipping `pre-commit`.
commit rc=0
```

I removed the worktree afterwards. `git worktree list` shows only this checkout, and `git branch` shows only `claude/project-thread-ko6xr3` and `main`: no branch left behind. In this checkout `.git/hooks/pre-commit` prints `make lint....Passed`, exit 0.

## 6. What I ran

```
$ python scripts/sort_dbt_yaml.py --check        # the 7 dbt YAML files
rc=0

$ make lint
ruff check: All checks passed!   ruff format --check: 75 files already formatted
sort_dbt_yaml.py --check: (no output) rc=0

$ uv run pytest -n0 -q tests/test_sort_dbt_yaml.py
7 passed in 2.42s

$ time make test
234 passed, 27 skipped in 178.18s (0:02:58)
real 3m2.128s
```

One more test than round 1 (233 to 234), the new one. The 27 skipped are the ClickHouse tests: there is no server here, so they didn't run. The PR doesn't touch ClickHouse.

## 7. Must-fix

None.

## 8. Notes (non-blocking)

1. **The error path has no test.** `main()`'s `path: message` and exit 1 work (§4), but no test covers them. A short subprocess test with a file that has `version` last would keep it that way.
2. **Round 1 notes 3 and 4 are left as they were.** A blank line after a `|` scalar travels with its item (cosmetic), and `core.hooksPath` makes `make hooks` fail with only "hooks failed; continuing". Both are fine to leave.

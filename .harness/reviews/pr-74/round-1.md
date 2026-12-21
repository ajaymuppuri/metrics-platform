# PR #74, round 1 review

Reviewed head: b8b8cadb9e3c7c5cd9b7b3d20904ab0f40c2903f (branch claude/project-thread-ko6xr3).

The dbt YAML is sorted by name, `make format` sorts it, `make lint` checks it, a pre-commit hook runs `make lint`, and CI runs `make lint` as its own step. No issue: the PR description's "What changed" bullets are the acceptance criteria. Two commits on top of `origin/main`: `5ac81a6` (sort script, re-sorted files, hook, docs) and `b8b8cad` (CI lint step).

## 1. Verdict

**CHANGES NEEDED.** The re-sorted files are correct: same data, same comments above the same items. `make test` and `make dbt ARGS=parse` pass. Two defects need fixing:

1. A comment above the first item of a list stays at the top, above the wrong item, when the list's key has an inline comment. That breaks the PR's own rule "a comment above an item moves with the item", and it does so silently.
2. Once the hook is installed, a commit fails in any worktree or branch that has no `.pre-commit-config.yaml`. Every branch cut from today's `main` is one of them, and AGENTS.md has parallel agents working in worktrees that share the hook.

Both fixes are one or a few lines.

## 2. Change map

| File | What it does now | Check |
|---|---|---|
| `scripts/sort_dbt_yaml.py` (new) | ruamel.yaml round trip. It sorts every list whose items all have a string `name`, at every depth, and skips `data_tests` and `tests`. It puts the top-level keys in order (`version`, `sources`, `models`, `semantic_models`, `metrics`). Comment lines move with the item below them; blank lines stay where they are. `--check` exits 1 and lists the files. | See §4. One bug (must-fix 1). |
| 7 files under `dbt/models/` | Re-sorted. | See §3: equal data and the same comments. |
| `Makefile` | `lint` adds `sort_dbt_yaml.py --check`. `format` adds the sort. New `hooks` target (`pre-commit install`, or a message when there's no git checkout), added to `INSTALL_STEPS`. | Has its `##` help text. Must-fix 2 is about the `hooks` line. |
| `.pre-commit-config.yaml` (new) | One `repo: local` hook, `language: system`, `entry: make lint`, `always_run`, `pass_filenames: false`. | Downloads nothing. pre-commit stashes unstaged changes, so it checks what is being committed. |
| `.github/workflows/ci.yml` | A `Lint` step (`make lint`) between Install and Test. | It fails fast and shows by name. `make test` runs lint again, which takes about a second. |
| `pyproject.toml`, `uv.lock`, README table | `ruamel-yaml` and `pre-commit` are dev dependencies, and both have purpose entries. | `update_readme_packages.py --check` passes. |
| AGENTS.md, README "Other commands", `dbt/README.md`, `docs/STRUCTURE.md` | The layer rule, the hook, `make hooks`, the new sorting section, and the tree entries (config, script, test, the CI line). | They match the behaviour. Every row of "Documentation moves with the code" that applies is covered. |
| `tests/test_sort_dbt_yaml.py` (new) | Hand-written input and expected YAML. Covers nested sorting, section order, comments, blank lines, `data_tests` order, idempotence, `--check`. | See §5. |

## 3. The 7 re-sorted files

I loaded each file at `origin/main` and at HEAD, put every named list in name order, and compared. I also checked the comments: for each comment line I recorded the next non-comment line (the item it sits above), and each line with an inline comment. Then I compared those as multisets.

```
_base_experiments.yml        data equal: True  comments same: True  lines 67 67   same lines: True
_base_revenue.yml            data equal: True  comments same: True  lines 430 430 same lines: True
_daily_revenue.yml           data equal: True  comments same: True  lines 249 249 same lines: True
_experiment_visitors.yml     data equal: True  comments same: True  lines 153 153 same lines: True
_revenue.yml                 data equal: True  comments same: True  lines 134 134 same lines: True
_presentation_revenue.yml    data equal: True  comments same: True  lines 21 21   same lines: True
_raw_sources.yml             data equal: True  comments same: True  lines 73 73   same lines: True
```

Unnamed lists (`data_tests`, `values`, `synonyms`) are not reordered by the normalisation, so "data equal" also proves they kept their order. No model uses a `contract`, so column order in YAML doesn't matter to dbt. `make dbt ARGS=parse` passes.

## 4. The sort script, tried on hand-made input

I ran `sorted_text` on about 30 inputs in `/tmp/rev74`. For each one I checked the output, a second run (idempotence), the loaded data after normalising named-list order, and that every comment line is still there.

**Correct:**

- A comment above the first item moves with it to the middle.
- Items without a `name` mixed in: the list is left alone.
- A list of 1: nested lists inside it are still sorted.
- Literal and folded scalars.
- Quoted names and values: the quote style is kept.
- A trailing comment at the end of the file, including after a nested last item.
- Comments between top-level sections move with their section.
- Inline comments on the last line of an item, and on the `name` line.
- A comment above an item that follows a flow list or flow mapping.
- A comment above the next key after a sorted list (`# tests` before `data_tests:`): it stays there.
- A comment between two keys inside an item.
- A derived metric's input metrics with `filter: |` and `offset_window`.
- Duplicate names keep their written order (the sort is stable).
- Blank lines stay in place.

Every case was idempotent, kept its data, and kept every comment line.

**Bug (must-fix 1):** if the key that holds the list has an inline comment, the comment above the first item does not move:

```yaml
# input
models:  # the models
  # about b
  - name: b
  - name: a
# output: "# about b" now sits above a
models:  # the models
  # about b
  - name: a
  - name: b
```

It fails the same way nested (`columns:  # in SQL order`). The reason: ruamel stores the inline comment and the lines below it as one token on the parent key, at index 2 (also at `seq.ca.comment[0]`). `take_before_first` reads only index 3 and `seq.ca.comment[1]`. No current file has this pattern, so the re-sorted files are not affected.

**Smaller things (notes):** see §9, notes 1 to 3.

## 5. Tests

- The expected YAML is written by hand. The comment above `SORTED` states the rules it follows. Nothing is computed from the script.
- Each test is independent. The file tests use `tmp_path`, and the subprocess runs use the script with an explicit path, so they never touch `dbt/models`.
- Missing: the inline-comment-on-the-key case from must-fix 1. Also missing: the `ValueError` path, a file that has no `version` or has `version` out of place.

## 6. The hook

- **This checkout:** `.git/hooks/pre-commit` is pre-commit's script, with `INSTALL_PYTHON` set to this checkout's `.venv`. Running it here prints `make lint....Passed`, exit 0.
- **Not a git checkout:** `make -f .../Makefile hooks` in `/tmp/rev74` prints "Not a git checkout: no pre-commit hook installed." and exits 0.
- **A worktree without the config file (must-fix 2):** in a worktree of `origin/main` (`/tmp/rev-main`, since removed), the shared hook exits 1:

  ```
  $ cd /tmp/rev-main && /home/user/metrics-platform/.git/hooks/pre-commit
  No .pre-commit-config.yaml file was found
  - To temporarily silence this, run `PRE_COMMIT_ALLOW_NO_CONFIG=1 git ...`
  ...
  hook rc = 1
  ```

  Worktrees share `.git/hooks`. So once anyone runs `make install` on this branch or on `main` after the merge, every other worktree on a branch cut before the merge can't commit until it rebases. AGENTS.md also says not to use `--no-verify`. `pre-commit install --allow-missing-config` makes the hook skip, with a message, when the file is missing (the flag exists in 4.7).

## 7. What I ran

```
$ time make test
ruff check: All checks passed!   ruff format --check: 74 files already formatted
sort_dbt_yaml.py --check: (no output, exit 0)
README.md package table is up to date.
233 passed, 27 skipped in 223.06s (0:03:43)
real 3m56.436s

$ make dbt ARGS=parse
Running with dbt=1.12.8 / Registered adapter: duckdb=1.11.1 / no errors

$ .git/hooks/pre-commit
make lint....Passed
```

This matches the PR's 233 passed and 27 skipped. The 27 skipped are the ClickHouse tests: there is no server here, so they didn't run. The PR doesn't touch ClickHouse.

## 8. Must-fix

1. **Comment above the first item stays behind when the list's key has an inline comment.** Reproducer in §4. Fix, in `take_before_first`: when `parent.ca.items[key][2]` holds more than one line, keep its first line (the inline comment) there, and take the rest as lines above the first item. Set `seq.ca.comment[0]` to the same shortened token. I tried this: both the top-level and the nested case come out right, and they are idempotent. Add the case to `tests/test_sort_dbt_yaml.py`.
2. **The shared hook blocks commits in worktrees and branches without `.pre-commit-config.yaml`.** Reproducer in §6. Fix: `$(UV) run --frozen pre-commit install --allow-missing-config` in the `hooks` target. Optionally add a line about it to the comment in `.pre-commit-config.yaml`.

## 9. Notes (non-blocking)

1. **Errors don't name the file.** A file with no `version`, or with `version` not first, while the sections are out of order, makes `order_top_level` raise `ValueError`. A multi-document file (`---`) raises a ruamel `ComposerError`. Either way `make lint` prints a traceback that doesn't say which file. Catching the error in `main()` and printing `path: message` would help. The `ValueError` refuses to sort instead of sorting. That's defensible, but the PR's "sections always come in this order" doesn't mention it. All current files have `version: 2` first.
2. **`--check` also fails on formatting, not only order.** The check compares the round-tripped text, so a file with `- name:` at column 0, CRLF line endings, or other ruamel-normalised layout is reported as "Not sorted", and `make format` re-indents it. The output is still valid and the data is the same. A message such as "Not sorted or not formatted" would be more accurate. Alternatively, document that the script also fixes indentation.
3. **A blank line after a `|` block scalar travels with it.** When the item above a blank line ends in a literal or folded scalar, ruamel counts the blank line as part of the scalar. That blank line moves with the item, and can end up at the end of the file. The data is the same and the result is idempotent; it's only cosmetic.
4. **`core.hooksPath`.** `pre-commit install` refuses when `core.hooksPath` is set. `make install` then prints "hooks failed; continuing", which is fine, but nothing tells the user why. That's rare, so it's only worth knowing.
5. **The hook uses the main checkout's `.venv` to start pre-commit.** If that `.venv` is deleted, commits in every worktree fail with "`pre-commit` not found" until `make install` runs again. This is pre-commit's normal behaviour. It may be worth a line in AGENTS.md next to "a new worktree shares the main checkout's hook".

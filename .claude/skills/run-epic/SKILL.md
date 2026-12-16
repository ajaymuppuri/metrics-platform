---
name: run-epic
description: Build the unblocked sub-issues of an epic in parallel. Sonnet implements each in its own worktree, Opus reviews, then a PR is opened and merged once review, open questions and CI are all clear.
argument-hint: <epic number> [issue numbers]
disable-model-invocation: true
---

# Build an epic's next issues

Arguments: $ARGUMENTS (the epic, then optionally the only issues to work on)

You coordinate. The `implementer` agent writes the code and the `reviewer` agent checks it; you don't do either yourself. By running this, the user asks you to push branches and open PRs for these issues. It also asks you to merge each PR, but only when all of these hold (step 5): the last reviewer said `APPROVE`, no question to the user about that issue is unanswered, and CI is green on the PR's current head. Otherwise the user merges. **Never push to `main`, force-push, close an issue by hand, or merge any other PR.**

## 1. Pick the issues

```bash
git fetch origin main
gh api "repos/{owner}/{repo}/issues/<epic>/sub_issues" --paginate --jq '.[] | "#\(.number) \(.state) \(.title)"'
gh pr list --state open --json number,title,headRefName,body,mergeable
```

Read the epic and every open sub-issue in full. An issue is ready when:

- every issue it names after `Depends on` is closed (mentions such as "can run in parallel with" aren't dependencies);
- no open PR closes it;
- it doesn't change a code file that another issue in this round, or an open PR, changes. Shared docs (`docs/`, READMEs) are fine.

If the user named issues, work on those only, and say so if one isn't ready. Take at most **three** at a time, lowest number first. Tell the user what starts, what waits and why, then start. If nothing is ready, say what it's waiting for and stop.

## 2. Implement

Start one `implementer` per issue, all in one message so they run in parallel. Give each the issue number, the epic number and the branch name `build/issue-<n>-<short-name>`. Keep each agent's ID: fixes go back to the same agent with SendMessage, so it keeps its worktree and what it learned.

It reports one of:

- `DONE`: go to review.
- `NEEDS DESIGN`: the issue is wrong or leaves something open. Don't decide it yourself. Ask the user, and let the other agents continue.
- `BLOCKED`: it couldn't get `make test` to pass. Stop this issue and report it.

## 3. Review, before any PR

Start a new `reviewer` with the issue number, the epic number, the branch and the worktree's path.

- `APPROVE`: go to step 4.
- `CHANGES NEEDED`: send the findings to the implementer, then have a new reviewer check the branch again.

After **two** rounds of fixes without approval, stop this issue and give the user the open findings.

## 4. Open the PR

```bash
git push -u origin <branch>
gh pr create --base main --head <branch> --title "<type>: <what it does>" --body-file <file>
gh pr checks <pr> --watch
```

The description has `Closes #<n>` and `Part of #<epic>`, what changed, how it was tested, what wasn't tested, and the reviewer's summary.

If CI fails, send the failing log to the implementer, have a reviewer check the new commits, then push. If it still fails after two attempts, stop and report. Before every later push, check that the PR is still open.

## 5. Merge

Merge the PR yourself only when **all** of these hold:

- the last `reviewer` on the PR's current head said `APPROVE` (any commit after the approval, including your own, needs a new approving review);
- no question you asked the user about this issue (a design question, `NEEDS DESIGN`, a decision card, an open finding you handed over) is still unanswered;
- CI is green on the PR's current head, and GitHub reports it mergeable with no conflicts.

Then merge with a merge commit (`gh api -X PUT repos/{owner}/{repo}/pulls/<pr>/merge -f merge_method=merge`), the way the repo's history already does. If any condition fails, leave the PR open, say which one, and let the user merge. A PR that merged lets the next issue in the chain start.

## 6. Report

One line per issue: the PR, its CI result and whether you merged it, or why it stopped and what you need from the user. Say what the open PRs will unblock once merged, and that `/run-epic <epic>` continues from there. If every sub-issue is closed, go through the epic's "Done when" list with the user instead.

## Picking up earlier work

GitHub and the branches hold the state, so this can be run again at any time.

- **A branch exists without a PR:** continue on it, don't start over.
- **An open PR conflicts with `main`:** have an implementer merge `origin/main` into the branch (no rebase), then review and push as above.
- **The earlier agent can't be resumed:** start a new implementer on the same branch. Its old worktree still holds the branch (`git worktree list`). If that worktree is clean, remove it with `git worktree remove`; if it has uncommitted changes, ask the user.

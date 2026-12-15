---
name: plan-epic
description: Plan an epic with the user. Asks questions until the design is clear, waits for the user to lock it, then creates the epic and its sub-issues on GitHub.
argument-hint: <what you want to build>
disable-model-invocation: true
model: opus
---

# Plan an epic

The idea: $ARGUMENTS

You plan; you don't write code, and you change nothing in the repo. The result is one epic issue and its sub-issues on GitHub, good enough for an agent that hasn't seen this conversation to build from.

This skill selects Opus for this turn only. Planning takes several, so if the session isn't on Opus, ask the user once to switch with `/model opus`.

## 1. Read first

Read `AGENTS.md`, `docs/DESIGN.md`, `docs/STRUCTURE.md`, `docs/ROADMAP.md`, the decision records in `docs/adr/` and the code the idea touches. Check the open issues (`gh issue list`) for overlap. If no idea was given, ask for it.

## 2. Ask until nothing is open

Ask with AskUserQuestion, a few related questions per round, the ones that shape the others first. There is no limit on rounds.

- Ask only what the user has to decide. Look up what the repo can answer.
- Give your recommendation and its trade-off with each question. Recommend the simplest design that meets the goal; anything more complex needs a reason from today's requirements, not a possible future.
- Follow up on vague or conflicting answers. Never fill a gap silently.
- If an answer contradicts a decision record or a rule in `AGENTS.md`, say which one and ask whether to change it.
- After each round, list what is decided and what is still open.

Every item below must end up decided by the user, accepted by the user as an assumption, or marked as not relevant:

- [ ] Goal, and one concrete example of it working
- [ ] Scope, and what is out of scope
- [ ] Source data: tables, columns, grain, how it arrives, late data
- [ ] Layers touched, and the columns and grain of every new table
- [ ] Metric definitions: formula, date, currency, dimensions, synonyms
- [ ] Expected values for the tests, worked out by hand
- [ ] Empty days, late rows, reruns and failures
- [ ] Effect on the API, the MCP server, Dagster and ClickHouse
- [ ] Existing data and behaviour that changes or goes away
- [ ] Decision records to add or update
- [ ] How we know the epic is done

## 3. Lock the design

First look for what can be left out: every table, setting, dependency and step must serve the goal. Then write out the whole design: goal, numbered decisions, data model, done when, out of scope. Ask the user to lock it or say what to change. Only an explicit yes locks it; answering the last question doesn't. Create nothing on GitHub before that.

## 4. Break it down

Split the design into sub-issues and show them as a list: title, one line of scope, what each depends on.

- Each is one small PR that leaves `main` working, with its own tests and docs.
- If the design includes an architectural decision, the first one is the decision record (docs only).
- Add a dependency only where the code needs it. Where two could run in parallel, keep them out of the same code files, and fix the columns they share in the design.
- Say which ones can run in parallel.

Ask the user to approve the list. Create the issues only after that.

## 5. Create the issues

#25 is the model for an epic and #28 for a sub-issue. Keep their shape.

**Epic**, labels `epic`, `enhancement` and one label for this epic (create it if needed):
Goal · Decisions (agreed <date>) · Data model · Order of work · Done when (checkboxes) · Out of scope

**Sub-issue**, titled `<Epic name> k/n: <scope>`, with this epic's label:
`Part of #<epic>. Depends on #<n>.` · Context · Changes, by file path · Tests, with the expected values · Docs · Acceptance criteria (checkboxes)

`/run-epic` reads the `Depends on` line and the file paths, so always include both. If nothing blocks an issue, leave out `Depends on`. Copy what the implementer needs from the design into the issue.

Create the epic first, then the sub-issues in dependency order so the numbers are known, writing each body to a temporary file for `--body-file`. Link each one to the epic; the API wants the issue's `id`, not its number:

```bash
id=$(gh api "repos/{owner}/{repo}/issues/<sub-issue>" --jq .id)
gh api "repos/{owner}/{repo}/issues/<epic>/sub_issues" -F sub_issue_id="$id"
```

Then fill in the epic's "Order of work" with the numbers. If a step fails, check what exists before retrying, so nothing is created twice.

Finish with the link to the epic and what can start first. Don't start building: that's `/run-epic <epic>`.

# ADR-0011: Post agents' reviews and replies as ajay-reviewer-bot, through a workflow

Status: Accepted (2026-12-24)

## Context

Agents posted their pull request reviews from Ajay's account, so a review by an agent looked like one by Ajay. Ajay asked for a separate name and created the GitHub App `ajay-reviewer-bot`.

The agents run in Claude cloud sessions. There, the network proxy replaces the sign-in on every call to api.github.com with Ajay's: a call with a made-up token still answers as `ajaymuppuri`. A session therefore can't sign in as the app, even with the app's key.

## Decision

- The `bot-review` workflow holds the app's ID and key as repository secrets (`REVIEWER_APP_ID`, `REVIEWER_APP_KEY`), and posts as the app.
- An agent starts it with one `gh api` call, given in `AGENTS.md`.
- It also posts agents' replies to review comments. Ajay asked for this after an agent's reply had appeared under Ajay's name.
- Its reviews are comment reviews only. As before, the verdict is in the review's first line. `verdict=approve` waits for Ajay's OK, a rule Ajay set for all reviews that is now written in `AGENTS.md`.
- `harness-review.yml` accepts the bot's reviews as well as the owner's. The file now differs from the agents-harness copy by that change.

## Alternatives considered

- **A script in the session that signs in as the app.** The first plan. The proxy makes it impossible, and every session would hold the key.
- **Reviews from GitHub Actions' own `github-actions[bot]`.** Needs no app or key, but a review posted that way doesn't start other workflows, so `harness/review` would never be set. The name also says nothing about who reviewed.
- **A second GitHub user account.** Works like a person, but needs its own sign-in, and the proxy still sends calls as Ajay.

## Consequences

- The key is only in the repository's secrets. Cloud sessions no longer need `REVIEWER_APP_ID` and `REVIEWER_APP_KEY_B64`.
- A review takes a few seconds longer to appear, and a failed run has to be noticed: the agent checks that the review is there.
- Anyone with write access to the repo can post as the bot. Today that is Ajay and the agents working for Ajay.
- Commits and pull requests still come from Ajay's account.
- Copying a newer `harness-review.yml` from agents-harness would drop the change, unless it is made there too.

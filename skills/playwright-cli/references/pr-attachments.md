<!-- Modified by the agent-harness maintainers from the upstream Apache-2.0 work; see LICENSE. -->

# Attaching Screenshots and Videos to Pull Requests

`gh` 2.99+ uploads local images and videos with the repeatable `--attach` flag on `gh pr create`, `gh pr comment`, `gh pr edit`, `gh issue create`, `gh issue comment` and `gh issue edit`. PNG, JPEG, GIF, WebP, SVG, MP4, MOV and WebM are accepted, so `playwright-cli screenshot` and `video-start` output can be attached as is.

## When to attach

Attach visual evidence when it saves the reviewer a checkout: a screenshot of a UI fix, a before/after pair, a short video of a new user-facing flow, or the failure state when filing a bug. Skip it for refactors, backend-only changes and anything the diff already shows.

## Account

Run every `gh` command here under the project's mapped account, never the active one. Prefix the command with that account's token for this one invocation (`GH_TOKEN=$(gh auth token --hostname "$HOST" --user "$ACCT" --no-refresh) gh ...`), taking `ACCT` and `HOST` from the project's entry in `forge-accounts.json` as shown in SKILL.md. Do not use `gh auth switch`. If the mapping or credential is missing, stop and tell the user. GitLab has no `--attach`: give the user the file path instead.

## From a local session

```bash
# capture the evidence
playwright-cli open http://localhost:3000/settings
playwright-cli screenshot --filename=settings-after.png
playwright-cli video-start settings-flow.webm
playwright-cli click e5
playwright-cli fill e7 "New name" --submit
playwright-cli video-stop

# attach when creating the PR; alt text goes after "#" (images only)
GH_TOKEN=$(gh auth token --hostname "$HOST" --user "$ACCT" --no-refresh) \
  gh pr create --title "fix(settings): keep name after save" --body-file body.md \
  --attach './settings-after.png#Settings page after saving' --attach ./settings-flow.webm

# or comment on an existing PR / issue
GH_TOKEN=$(gh auth token --hostname "$HOST" --user "$ACCT" --no-refresh) \
  gh pr comment 123 --body "Recorded the new flow end to end." --attach ./settings-flow.webm
GH_TOKEN=$(gh auth token --hostname "$HOST" --user "$ACCT" --no-refresh) \
  gh issue comment 456 --body "Failure state after submitting the form." --attach ./failure.png
```

Reference the file in the body as `![alt](./settings-after.png)` to place it inline and `gh` rewrites the path to the uploaded URL. Unreferenced attachments are appended at the end in flag order.

## Limits

- Images up to 10 MB, videos up to 10 MB on free plans and 100 MB on paid plans, so keep recordings short.
- Alt text is not supported on videos.
- Uploads need push access to the repository.
- Available on GitHub.com and GitHub Enterprise Cloud only.

For a polished walkthrough of a new feature, record a hero script as described in [video-recording.md](video-recording.md) and attach the resulting WebM the same way.

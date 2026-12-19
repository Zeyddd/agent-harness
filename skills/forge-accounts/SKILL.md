---
name: forge-accounts
description: "Run GitHub or GitLab API actions under the intended account. Use for any forge API call (issues, pull or merge requests, releases, repository settings) and when checking which identity clones, pushes or authors commits."
---

# Forge accounts

## When to use
Any GitHub or GitLab API action, and any question about which account or identity a forge operation uses. Ordinary local Git work without a forge API call does not need this skill.

## Prerequisites
The agent-harness forge helper (`harness.py`, at the path the global instructions give) and its private project mapping `forge-accounts.json`. If the helper is missing or fails to run, stop and tell the user what is missing. Do not fall back to a plain `gh` or `glab` call under whatever account is active, and do not switch identities. Without a mapping for the project, use the explicit selection in step 1 only for an account the user named; otherwise ask.

## Procedure
1. Find the project's forge identity. Run the forge command from the global instructions (`harness.py forge --project <label> -- <endpoint>`); project-to-account mappings live in the private `forge-accounts.json` named there. If no mapping exists, select one explicitly with `--client gh|glab --host <hostname> --account <username>`.
2. Keep that one account for the whole task. Other accounts in `forge-accounts.json` belong to other projects: don't use one because you can see it, and show only the selected project's entry. Switch only when the user tells you to use another account for this task.
3. Keep credentials in the native credential store and in the child environment of the single command that needs them. Do not switch the shared active CLI account, log a credential, or put one in a prompt, file or Git history.
4. If the intended identity is unavailable, stop and report it. A missing binding or credential needs the user's decision or a native sign-in, not a fallback to another account.
5. Treat clone and push authentication, commit authorship and API identity as three separate things, and verify each one the task depends on.

## Limits
- Selecting an identity grants no additional authority: publishing, modifying remote state or merging still needs the user's approval for that action.
- T3's built-in GitHub panel chooses its account per environment and hostname. Project instructions and this helper do not change that behaviour.

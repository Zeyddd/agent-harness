---
name: next-instant-navigation
description: "Next.js 16.3+ instant-navigation work in four stages: adopt Cache Components, optimize the static shell with instant() tests, adopt Partial Prefetching, optimize prefetching. Type-to-run only; adds test infrastructure and long loops."
disable-model-invocation: true
---

# Next.js instant navigation

One Next.js 16.3+ workflow in four stages. Pick the stage that matches the current state of the app, read its playbook in full, and follow it. Do not start a later stage on an app that has not finished the earlier one.

| State of the app | Read |
|---|---|
| Cache Components not yet on; enable `cacheComponents` and resolve blocking routes | [Cache Components adoption](references/cache-components-adoption.md) |
| Cache Components on; grow the static shell, fix slow first paint or non-instant navigation, add `instant()` coverage | [Cache Components optimizer](references/cache-components-optimizer/PLAYBOOK.md) |
| Cache Components on, Partial Prefetching not yet on; enable `partialPrefetching` and resolve its insights | [Partial Prefetching adoption](references/partial-prefetching-adoption/PLAYBOOK.md) |
| Both adopted; choose what each client navigation includes before the click | [Partial Prefetching optimizer](references/partial-prefetching-optimizer/PLAYBOOK.md) |

Each playbook sequences the work; per-error recipes live in the Next.js dev overlay and docs. These playbooks add test infrastructure and run long loops, so use them only when the user asks for this work.

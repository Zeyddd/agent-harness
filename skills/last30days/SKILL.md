---
name: last30days
description: "Research what practitioners recently observed about a product, library or technique, with dated public discussions and links."
disable-model-invocation: true
---

Choose exact dates; the default covers the latest 30 UTC calendar days. For a software topic run `python3 <skill-dir>/scripts/public_research.py "<topic>"` (Windows: `py -3`). It queries public Hacker News and GitHub in parallel and reports the health of each search. Where relevant, use the host web search for dated posts on Reddit, forums, release announcements and public social discussions; open the original and verify the date and author. Mark sources with blocked or missing results. Separate first-hand reports from reposts; cite source links, qualify engagement-based claims, and verify claims about software behavior against official docs or release notes. Read [the upstream synthesis guidance](references/synthesis.md) for selecting concrete examples and grouping conflicting accounts. A sparse week can yield no evidence.

This adaptation directly queries two public APIs. For a separately configured native provider integration, see the [full upstream engine at this revision](https://github.com/mvanhorn/last30days-skill/tree/70c5b3dbcb42d58f8f901f181ba82651c3ba2350/skills/last30days). Use only sources configured for the user’s task.
